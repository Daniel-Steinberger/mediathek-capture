"""Tests für mpv-Widget (mit Fake-libmpv), Transportleiste und Timeline."""

import ctypes.util
import importlib
import sys
from typing import ClassVar

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent

from mediathek_capture.gui import app as app_mod
from mediathek_capture.gui.player import mpv_widget as mw
from mediathek_capture.gui.player.controls import TimelineWidget, TransportBar, fmt_time


class FakeMpv:
    """Nachbildung der python-mpv-API für Widget-Tests ohne echte Hardware."""

    instances: ClassVar[list] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.observers = {}
        self.pause = False
        self.commands = []
        self.played = []
        self.seeks = []
        self.time_pos = None
        self.terminated = False
        self.volume = 100
        self.mute = False
        self.alang = None
        self.start = 'none'
        self.key_bindings = {}
        FakeMpv.instances.append(self)

    def register_key_binding(self, keydef, callback_or_cmd, mode='force'):
        self.key_bindings[keydef] = callback_or_cmd

    def property_observer(self, name):
        def decorator(fn):
            self.observers[name] = fn
            return fn

        return decorator

    def play(self, source):
        self.played.append(source)

    def stop(self):
        self.commands.append('stop')

    def seek(self, amount, reference='relative', precision='exact'):
        self.seeks.append((amount, reference))

    def command(self, *args):
        self.commands.append(args)

    def terminate(self):
        self.terminated = True


@pytest.fixture
def fake_mpv(monkeypatch):
    FakeMpv.instances.clear()
    monkeypatch.setattr(mw, 'MPV_AVAILABLE', True)
    monkeypatch.setattr(mw, 'mpv', type('m', (), {'MPV': FakeMpv}))
    return FakeMpv


class TestMpvWidget:
    def test_widget_with_fake_mpv(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        assert w.available
        backend = fake_mpv.instances[0]

        # demuxer-lavf-o ist eine Key-Value-Liste: Werte mit Kommas müssen
        # gequotet sein, sonst lehnt libmpv die Option ab (Fehlercode -7)
        whitelist = backend.kwargs['demuxer_lavf_o']
        assert whitelist == 'protocol_whitelist="file,http,https,tcp,tls,crypto,data"'

        w.play('https://x/master.m3u8')
        assert backend.played == ['https://x/master.m3u8']
        assert backend.pause is False
        assert backend.start == 'none'

        w.play('/pfad/timeshift.m3u8', start_s=421.5)
        assert backend.start == '421.500'

        w.toggle_pause()
        assert backend.pause is True

        w.seek(12.5)
        w.seek_relative(-5)
        assert backend.seeks == [(12.5, 'absolute'), (-5, 'relative')]

        w.frame_step()
        w.frame_step(backwards=True)
        assert 'frame-step' in backend.commands[0]
        assert 'frame-back-step' in backend.commands[1]

        backend.time_pos = 3.5
        assert w.position_s == 3.5
        backend.time_pos = None
        assert w.position_s == 0.0

        w.stop()
        assert w._current_source is None

        w.close_player()
        assert backend.terminated
        w.close_player()  # zweiter Aufruf ist harmlos

    def test_forces_c_numeric_locale_before_mpv_init(self, qtbot, fake_mpv, monkeypatch):
        """Qt setzt LC_NUMERIC bei QApplication-Erzeugung auf die Umgebung
        zurueck; libmpv 2.2 segfaultet dann beim Parsen der Options-Strings.
        Das Widget muss LC_NUMERIC=C unmittelbar vor mpv.MPV() erzwingen."""
        import locale

        events = []
        real_setlocale = locale.setlocale

        def spy(category, *args):
            if args:
                events.append(('setlocale', category, args[0]))
            return real_setlocale(category, *args)

        monkeypatch.setattr(mw.locale, 'setlocale', spy)

        class RecordingMpv(fake_mpv):
            def __init__(self, **kwargs):
                events.append(('mpv_init',))
                super().__init__(**kwargs)

        monkeypatch.setattr(mw, 'mpv', type('m', (), {'MPV': RecordingMpv}))

        w = mw.MpvWidget()
        qtbot.addWidget(w)

        set_c = ('setlocale', locale.LC_NUMERIC, 'C')
        assert set_c in events
        assert events.index(set_c) < events.index(('mpv_init',))

    def test_observers_emit_signals(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        backend = fake_mpv.instances[0]
        positions, durations, playing = [], [], []
        w.position_changed.connect(positions.append)
        w.duration_changed.connect(durations.append)
        w.playing_changed.connect(playing.append)

        backend.observers['time-pos']('time-pos', 7.25)
        backend.observers['time-pos']('time-pos', None)  # ignoriert
        backend.observers['duration']('duration', 60.0)
        backend.observers['duration']('duration', None)  # ignoriert
        backend.observers['pause']('pause', True)
        assert positions == [7.25]
        assert durations == [60.0]
        assert playing == [False]

    def test_controls_noop_without_source(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        backend = fake_mpv.instances[0]
        w.toggle_pause()
        w.seek(1)
        w.seek_relative(1)
        w.frame_step()
        assert backend.seeks == [] and backend.commands == []

    def test_seek_tolerates_not_ready(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        backend = fake_mpv.instances[0]

        def boom(*a, **kw):
            raise SystemError('mpv not ready')

        backend.seek = boom
        w.play('x')
        w.seek(1)  # darf nicht durchschlagen
        w.seek_relative(1)

    def test_unavailable_shows_hint(self, qtbot, monkeypatch):
        monkeypatch.setattr(mw, 'MPV_AVAILABLE', False)
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        assert not w.available
        # alle Steueraufrufe sind No-Ops
        w.play('x')
        w.stop()
        w.toggle_pause()
        w.seek(1)
        w.seek_relative(1)
        w.frame_step()
        w.toggle_mute()
        w.add_volume(5)
        w.set_audio_language('de')
        assert w.position_s == 0.0
        w.close_player()

    def test_video_and_audio_info_signals(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        backend = fake_mpv.instances[0]
        videos, audios, eofs = [], [], []
        w.video_info_changed.connect(videos.append)
        w.audio_info_changed.connect(audios.append)
        w.eof_reached.connect(eofs.append)

        backend.observers['width']('width', 1280)
        assert videos == []  # Höhe fehlt noch
        backend.observers['height']('height', 720)
        assert videos == ['1280x720']
        backend.observers['width']('width', None)  # ignoriert
        backend.observers['height']('height', None)  # ignoriert

        backend.observers['audio-params'](
            'audio-params', {'format': 'floatp', 'samplerate': 48000, 'channels': 'stereo'}
        )
        backend.observers['audio-params']('audio-params', None)
        assert audios == ['floatp 48 kHz stereo', '']

        backend.observers['eof-reached']('eof-reached', True)
        backend.observers['eof-reached']('eof-reached', None)
        assert eofs == [True, False]

    def test_format_audio_partial_dicts(self):
        fmt = mw.MpvWidget._format_audio
        assert fmt(None) == ''
        assert fmt({'format': 'aac'}) == 'aac'
        assert fmt({'samplerate': 44100}) == '44.1 kHz'
        assert fmt({'channels': '5.1'}) == '5.1'
        assert fmt({}) == ''

    def test_mute_volume_and_audio_language(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        backend = fake_mpv.instances[0]

        w.toggle_mute()
        assert backend.mute is True
        w.toggle_mute()
        assert backend.mute is False

        w.add_volume(50)  # 100 -> 130 (geklemmt)
        assert backend.volume == 130
        w.add_volume(-200)  # -> 0 (geklemmt)
        assert backend.volume == 0

        w.set_audio_language('de')
        assert backend.alang == 'de'
        w.set_audio_language(None)
        assert backend.alang == ''

    def test_click_grabs_focus(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        assert w.focusPolicy() == Qt.FocusPolicy.StrongFocus
        w.mousePressEvent(press_at(w, 10))  # darf nicht crashen (setFocus offscreen)

    def test_double_click_emits_signal(self, qtbot, fake_mpv):
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        clicks = []
        w.double_clicked.connect(lambda: clicks.append(True))
        w.mouseDoubleClickEvent(press_at(w, 10))
        assert clicks == [True]

    def test_mpv_mouse_bindings_emit_signals(self, qtbot, fake_mpv):
        """Klicks auf die Videofläche schluckt das native mpv-Fenster;
        sie kommen über mpvs Input-System als Key-Binding zurück."""
        w = mw.MpvWidget()
        qtbot.addWidget(w)
        backend = fake_mpv.instances[0]
        clicks, doubles = [], []
        w.clicked.connect(lambda: clicks.append(True))
        w.double_clicked.connect(lambda: doubles.append(True))

        backend.key_bindings['MBTN_LEFT']('d-', 'MBTN_LEFT', None, None, None)
        backend.key_bindings['MBTN_LEFT']('u-', 'MBTN_LEFT', None, None, None)  # ignoriert
        assert clicks == [True]

        backend.key_bindings['MBTN_LEFT_DBL']('d-', 'MBTN_LEFT_DBL', None, None, None)
        backend.key_bindings['MBTN_LEFT_DBL']('u-', 'MBTN_LEFT_DBL', None, None, None)
        assert doubles == [True]


class TestModuleImportFallbacks:
    def test_import_without_libmpv_sets_flag(self, monkeypatch):
        """Simulierter Import-Fehler: MPV_AVAILABLE wird False."""
        monkeypatch.setitem(sys.modules, 'mpv', None)  # Import schlägt fehl
        monkeypatch.setattr(ctypes.util, 'find_library', lambda name: None)
        monkeypatch.setattr(mw, 'data_dir', lambda: importlib.import_module('pathlib').Path('/x'))
        module = importlib.reload(mw)
        try:
            assert module.MPV_AVAILABLE is False
            assert module.MPV_ERROR
        finally:
            monkeypatch.undo()
            importlib.reload(mw)

    def test_preload_skips_when_system_lib_present(self, monkeypatch):
        monkeypatch.setattr(ctypes.util, 'find_library', lambda name: 'libmpv.so.2')
        mw._preload_local_libmpv()  # kehrt sofort zurück

    def test_preload_without_candidates(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ctypes.util, 'find_library', lambda name: None)
        monkeypatch.delenv('MEDIATHEK_CAPTURE_LIBMPV', raising=False)
        monkeypatch.setattr(mw, 'data_dir', lambda: tmp_path)
        mw._preload_local_libmpv()  # kein libmpv-Verzeichnis -> no-op

    def test_preload_env_override(self, monkeypatch, tmp_path):
        """MEDIATHEK_CAPTURE_LIBMPV (z.B. aus dem AppImage-AppRun) hat Vorrang."""
        bundled = tmp_path / 'bundle'
        bundled.mkdir()
        (bundled / 'libmpv.so.2').write_bytes(b'x')
        loaded: list[str] = []
        monkeypatch.setattr(ctypes.util, 'find_library', lambda name: None)
        monkeypatch.setattr(
            ctypes,
            'CDLL',
            lambda path, mode=0: loaded.append(path),  # type: ignore[misc]
        )
        monkeypatch.setenv('MEDIATHEK_CAPTURE_LIBMPV', str(bundled))
        monkeypatch.setattr(mw, 'data_dir', lambda: tmp_path / 'unbenutzt')
        mw._preload_local_libmpv()
        assert loaded == [str(bundled / 'libmpv.so.2')]
        assert ctypes.util.find_library('mpv') == 'libmpv.so.2'


class TestAppPreload:
    def test_preload_syslibs_paths(self, tmp_path, monkeypatch, caplog):
        libdir = tmp_path / 'libmpv'
        libdir.mkdir()
        (libdir / 'kaputt.so.1').write_bytes(b'kein elf')  # OSError-Pfad
        (libdir / 'voll.so.1.2.3').write_bytes(b'x')  # wird übersprungen (kein SONAME)
        monkeypatch.setattr(app_mod, 'data_dir', lambda: tmp_path)
        with caplog.at_level('WARNING'):
            app_mod._preload_local_syslibs()
        assert any('kaputt' in r.message for r in caplog.records)

    def test_preload_without_dir(self, tmp_path, monkeypatch):
        monkeypatch.setattr(app_mod, 'data_dir', lambda: tmp_path / 'fehlt')
        app_mod._preload_local_syslibs()

    def test_prepare_environment_wayland(self, monkeypatch):
        monkeypatch.setenv('XDG_SESSION_TYPE', 'wayland')
        monkeypatch.delenv('QT_QPA_PLATFORM', raising=False)
        monkeypatch.setattr(app_mod, '_preload_local_syslibs', lambda: None)
        app_mod._prepare_environment()
        import os

        assert os.environ['QT_QPA_PLATFORM'] == 'xcb'

    def test_prepare_environment_x11(self, monkeypatch):
        monkeypatch.setenv('XDG_SESSION_TYPE', 'x11')
        monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
        monkeypatch.setattr(app_mod, '_preload_local_syslibs', lambda: None)
        app_mod._prepare_environment()
        import os

        assert os.environ['QT_QPA_PLATFORM'] == 'offscreen'


class TestAppIcon:
    def test_icon_has_all_sizes_and_colors(self, qtbot):
        from PySide6.QtCore import QSize

        from mediathek_capture.gui.icon import ICON_SIZES, LIGHT, RED, SLATE, _paint, app_icon

        icon = app_icon()
        assert not icon.isNull()
        sizes = {(s.width(), s.height()) for s in icon.availableSizes()}
        assert all((n, n) in sizes for n in ICON_SIZES)
        assert not icon.pixmap(QSize(32, 32)).isNull()

        img = _paint(64).toImage()
        assert img.pixelColor(1, 1).alpha() == 0  # Ecke transparent
        assert img.pixelColor(32, 47).getRgb() == SLATE.getRgb()  # Gehäuse
        assert img.pixelColor(21, 36).getRgb() == LIGHT.getRgb()  # Uhr-Zifferblatt
        assert img.pixelColor(43, 41).getRgb() == RED.getRgb()  # Aufnahmepunkt
        assert img.pixelColor(41, 24).getRgb() == LIGHT.getRgb()  # Play-Dreieck

    def test_small_variant_uses_bolder_glyphs(self, qtbot):
        from mediathek_capture.gui.icon import RED, _paint

        img = _paint(16).toImage()  # small-Zweig (kräftigere Glyphen)
        assert img.pixelColor(11, 10).getRgb() == RED.getRgb()  # Punkt bei 16 px sichtbar


class TestGuiLogging:
    @pytest.fixture
    def restore_root_logging(self):
        """Root-Logger sichern und wiederherstellen (Tests teilen ihn)."""
        import logging

        root = logging.getLogger()
        saved_handlers, saved_level = list(root.handlers), root.level
        yield root
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)

    def test_setup_writes_python_and_qt_messages_to_file(
        self, tmp_path, monkeypatch, restore_root_logging
    ):
        import logging
        from typing import cast

        from PySide6.QtCore import QMessageLogContext, QtMsgType

        ctx = cast('QMessageLogContext', None)  # bewusste None-Injektion
        installed = []
        monkeypatch.setattr(app_mod, 'log_dir', lambda: tmp_path / 'logs')
        monkeypatch.setattr(app_mod, 'qInstallMessageHandler', installed.append)

        path = app_mod._setup_gui_logging()
        assert path == tmp_path / 'logs' / 'gui.log'
        assert installed == [app_mod._qt_message_handler]
        assert restore_root_logging.level == logging.INFO

        logging.getLogger('mediathek_capture.test').info('Python-Zeile')
        app_mod._qt_message_handler(QtMsgType.QtWarningMsg, ctx, 'Qt-Warnung')
        app_mod._qt_message_handler(QtMsgType.QtCriticalMsg, ctx, 'Qt-Kritisch')
        for handler in restore_root_logging.handlers:
            handler.flush()
        text = path.read_text()
        assert 'Python-Zeile' in text
        assert 'WARNING qt: Qt-Warnung' in text
        assert 'ERROR   qt: Qt-Kritisch' in text

    def test_setup_preserves_verbose_level(self, tmp_path, monkeypatch, restore_root_logging):
        import logging

        monkeypatch.setattr(app_mod, 'log_dir', lambda: tmp_path / 'logs')
        monkeypatch.setattr(app_mod, 'qInstallMessageHandler', lambda h: None)
        restore_root_logging.setLevel(logging.DEBUG)  # wie 'mcap --verbose gui'
        app_mod._setup_gui_logging()
        assert restore_root_logging.level == logging.DEBUG

    def test_log_dir_is_app_specific(self):
        from mediathek_capture.storage.paths import log_dir

        assert 'mediathek-capture' in str(log_dir())

    def test_redirect_stderr_dups_fd2(self, tmp_path, monkeypatch):
        import os

        calls = []
        monkeypatch.setattr(os, 'dup2', lambda src, dst: calls.append(dst))
        app_mod._redirect_stderr(tmp_path / 'gui.log')
        assert calls == [2]
        assert (tmp_path / 'gui.log').exists()  # Datei wurde angelegt


class TestFmtTime:
    def test_formats(self):
        assert fmt_time(0) == '0:00:00.000'
        assert fmt_time(3661.5) == '1:01:01.500'
        assert fmt_time(-3) == '0:00:00.000'


def press_at(widget, x: float, y: float = 10):
    return QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(x, y),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


class TestTimeline:
    def test_seek_by_click_and_drag(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(101, 36)
        tl.set_duration(100.0)
        seeks = []
        tl.seek_requested.connect(seeks.append)
        tl.mousePressEvent(press_at(tl, 50))
        assert seeks and 45 < seeks[0] < 55
        move = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(75, 10),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        tl.mouseMoveEvent(move)
        assert 70 < seeks[-1] < 80

    def test_click_without_duration_is_ignored(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        seeks = []
        tl.seek_requested.connect(seeks.append)
        tl.mousePressEvent(press_at(tl, 50))
        move = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(75, 10),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        tl.mouseMoveEvent(move)
        assert seeks == []

    def test_painting_with_all_elements(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(200, 36)
        tl.set_duration(100.0)
        tl.set_position(30.0)
        tl.set_marks(10.0, 80.0)
        tl.set_keyframes([0.0, 25.0, 50.0, 75.0])
        image = tl.grab()  # löst paintEvent aus
        assert not image.isNull()
        # nur In-Marker (Out offen) und Nullduration-Pfad
        tl.set_marks(10.0, None)
        assert not tl.grab().isNull()
        tl.set_duration(0.0)
        assert not tl.grab().isNull()

    def test_painting_with_ranges_and_epg(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.set_duration(100.0)
        tl.set_downloaded_ranges([(10.0, 30.0), (50.0, 60.0)])
        tl.set_epg_blocks([(0.0, 40.0, 'Tagesschau'), (40.0, 100.0, 'Tatort')])
        assert tl.minimumHeight() == TimelineWidget.BAR_H + TimelineWidget.EPG_H
        tl.resize(200, tl.minimumHeight())
        assert not tl.grab().isNull()
        tl.set_epg_blocks([])
        assert tl.minimumHeight() == TimelineWidget.BAR_H
        assert not tl.grab().isNull()

    def test_tooltip_text_variants(self, qtbot):
        from datetime import datetime, timezone

        from mediathek_capture.gui.player.timemap import FixedStartMapper

        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(101, 36)
        assert tl.tooltip_text_at(50) is None  # keine Dauer -> kein Tooltip

        tl.set_duration(100.0)
        text = tl.tooltip_text_at(50)
        assert text is not None and text.startswith('0:00:')  # nur Positionszeit

        start = datetime(2026, 7, 3, 20, 15, 0, tzinfo=timezone.utc)
        tl.set_mapper(FixedStartMapper(start))
        text = tl.tooltip_text_at(0)
        assert text is not None and '20:15:00' in text and '(0:00:00.000)' in text

        tl.set_epg_blocks([(0.0, 60.0, 'Tagesschau')])
        text = tl.tooltip_text_at(0)
        assert text is not None and text.endswith('\nTagesschau')
        text = tl.tooltip_text_at(100)  # hinter dem EPG-Block
        assert text is not None and 'Tagesschau' not in text

    def test_click_on_epg_strip_seeks_to_programme_start(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.set_duration(100.0)
        tl.set_epg_blocks([(10.0, 60.0, 'Tagesschau'), (60.0, 90.0, 'Wetter')])
        tl.resize(101, tl.minimumHeight())
        strip_y = tl._bar_height() + 5
        seeks = []
        tl.seek_requested.connect(seeks.append)

        tl.mousePressEvent(press_at(tl, 50, strip_y))  # in 'Tagesschau'
        assert seeks == [10.0]
        tl.mousePressEvent(press_at(tl, 70, strip_y))  # in 'Wetter'
        assert seeks == [10.0, 60.0]
        tl.mousePressEvent(press_at(tl, 95, strip_y))  # hinter dem letzten Block
        assert seeks == [10.0, 60.0]
        # Klick in der Suchleiste darüber bleibt ein normaler Positions-Seek
        tl.mousePressEvent(press_at(tl, 50, 10))
        assert 45 < seeks[-1] < 55

    def test_drag_on_epg_strip_does_not_scrub(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.set_duration(100.0)
        tl.set_epg_blocks([(0.0, 100.0, 'Sendung')])
        tl.resize(101, tl.minimumHeight())
        seeks = []
        tl.seek_requested.connect(seeks.append)
        move = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(75, tl._bar_height() + 5),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        tl.mouseMoveEvent(move)
        assert seeks == []

    def test_tooltip_hints_epg_click_only_on_strip(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.set_duration(100.0)
        tl.set_epg_blocks([(0.0, 100.0, 'Sendung')])
        tl.resize(101, tl.minimumHeight())
        on_strip = tl.tooltip_text_at(50, tl._bar_height() + 5)
        assert on_strip is not None and 'Sendungsanfang' in on_strip
        on_bar = tl.tooltip_text_at(50, 10)
        assert on_bar is not None and 'Sendungsanfang' not in on_bar

    def test_hover_shows_tooltip(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(101, 36)
        hover = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(50, 10),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        tl.mouseMoveEvent(hover)  # ohne Dauer -> kein Tooltip, kein Crash
        tl.set_duration(100.0)
        tl.mouseMoveEvent(hover)  # zeigt QToolTip (offscreen ohne Assertion)


class TestTimelineView:
    def test_view_mapping_and_click(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(101, 36)
        tl.set_duration(1000.0)
        tl.set_view(100.0, 200.0)
        assert tl._t_for(50) == 150.0
        assert tl._x_for(150.0) == 50
        seeks = []
        tl.seek_requested.connect(seeks.append)
        tl.mousePressEvent(press_at(tl, 50))
        assert seeks == [150.0]  # globale Sekunden im Ausschnitt

    def test_view_end_none_follows_duration(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(101, 36)
        tl.set_duration(1000.0)
        tl.set_view(900.0, None)
        assert tl._view_range() == (900.0, 1000.0)
        tl.set_duration(1200.0)  # Dauer wächst -> Ende folgt
        assert tl._view_range() == (900.0, 1200.0)

    def test_view_clamping_and_future(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(101, 36)
        tl.set_duration(100.0)
        # Ende über der Dauer bleibt stehen (Zukunftsbereich hinter der Live-Kante)
        tl.set_view(50.0, 500.0)
        assert tl._view_range() == (50.0, 500.0)
        seeks = []
        tl.seek_requested.connect(seeks.append)
        tl.mousePressEvent(press_at(tl, 100))  # Klick in die Zukunft
        assert seeks == [100.0]  # auf die Dauer (Live-Kante) geklemmt
        assert not tl.grab().isNull()  # Zukunftshintergrund zeichnet

        tl.set_view(150.0, 120.0)  # Start hinter dem Ende -> geklemmt
        v0, v1 = tl._view_range()
        assert v0 == v1 == 120.0
        assert tl._x_for(50.0) == 0  # degenerierter Bereich crasht nicht
        assert tl._t_for(50) == 120.0

    def test_paint_with_active_view(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.set_duration(1000.0)
        tl.set_epg_blocks([(0.0, 500.0, 'Davor'), (500.0, 1000.0, 'Danach')])
        tl.set_downloaded_ranges([(0.0, 50.0), (600.0, 700.0)])
        tl.set_marks(10.0, 950.0)
        tl.set_view(500.0, 800.0)
        tl.resize(200, tl.minimumHeight())
        assert not tl.grab().isNull()  # Elemente außerhalb zeichnen harmlos


class TestEpgArrows:
    def make(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.set_duration(1000.0)
        # Block ragt links raus, einer passt, einer endet in der Zukunft
        tl.set_epg_blocks(
            [(-100.0, 300.0, 'Frueher'), (300.0, 700.0, 'Mitte'), (700.0, 1200.0, 'Laeuft noch')]
        )
        tl.set_view(100.0, 1000.0)
        tl.resize(1001, tl.minimumHeight())
        return tl

    def test_labels_show_cut_and_aligned_arrows(self, qtbot):
        tl = self.make(qtbot)
        assert tl._epg_label((-100.0, 300.0, 'Frueher')) == '⇠ Frueher'
        assert tl._epg_label((300.0, 700.0, 'Mitte')) == 'Mitte'
        tl.set_view(100.0, 1200.0)  # Ende exakt am Sichtbereichs-Ende -> ausgerichtet
        assert tl._epg_label((700.0, 1200.0, 'Laeuft noch')) == 'Laeuft noch ⇥'
        tl.set_view(300.0, 1000.0)  # Anfang exakt am Sichtbereichs-Anfang
        assert tl._epg_label((300.0, 700.0, 'Mitte')) == '⇤ Mitte'
        assert tl._epg_label((700.0, 1200.0, 'Laeuft noch')) == 'Laeuft noch ⇢'

    def test_arrow_click_emits_align_signals(self, qtbot):
        tl = self.make(qtbot)
        strip_y = tl._bar_height() + 5
        starts, ends, seeks = [], [], []
        tl.zoom_align_start.connect(starts.append)
        tl.zoom_align_end.connect(ends.append)
        tl.seek_requested.connect(seeks.append)

        # linker Pfeil des links abgeschnittenen Blocks (Blockanfang < 0 -> geklemmt)
        bx1, _ = tl._epg_block_rect_x((-100.0, 300.0, 'Frueher'))
        tl.mousePressEvent(press_at(tl, bx1 + 5, strip_y))
        assert starts == [0.0]
        # rechter Pfeil des in die Zukunft laufenden Blocks
        _, bx2 = tl._epg_block_rect_x((700.0, 1200.0, 'Laeuft noch'))
        tl.mousePressEvent(press_at(tl, bx2 - 5, strip_y))
        assert ends == [1200.0]
        # Klick in der Blockmitte bleibt der Sendungsanfang-Seek
        tl.mousePressEvent(press_at(tl, tl._x_for(500.0), strip_y))
        assert seeks == [300.0]

    def test_no_arrow_zone_when_block_too_narrow(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.set_duration(1000.0)
        tl.set_epg_blocks([(-100.0, 105.0, 'Schmal')])
        tl.set_view(100.0, 1000.0)
        tl.resize(1001, tl.minimumHeight())
        assert tl._epg_arrow_hit(2, (-100.0, 105.0, 'Schmal')) is None

    def test_paint_with_arrows_and_future(self, qtbot):
        tl = self.make(qtbot)
        tl.set_view(100.0, 1200.0)  # inkl. Zukunftsbereich
        assert not tl.grab().isNull()


def funnel_press(x: float, y: float = 12):
    return QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(x, y),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def funnel_move(x: float, y: float = 12):
    return QMouseEvent(
        QMouseEvent.Type.MouseMove,
        QPointF(x, y),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


class TestZoomFunnel:
    def make(self, qtbot, duration=10000.0):
        from mediathek_capture.gui.player.controls import ZoomFunnelWidget

        f = ZoomFunnelWidget()
        qtbot.addWidget(f)
        f.resize(1001, f.FUNNEL_H)
        f.set_duration(duration)
        f.start = 0.0  # voller Bereich für deterministische Drag-Ziele
        f._user_adjusted = True  # rollierender Default soll nicht dazwischenfunken
        changes = []
        f.range_changed.connect(lambda s, e: changes.append((s, e)))
        return f, changes

    def test_default_is_last_hour_sticky(self, qtbot):
        f, changes = self.make(qtbot)
        f.reset_default()
        assert changes[-1] == (10000.0 - 3600.0, None)
        assert f.effective_end() == 10000.0

    def test_drag_left_handle(self, qtbot):
        f, changes = self.make(qtbot)
        f.mousePressEvent(funnel_press(0))  # linker Griff (bei 0)
        f.mouseMoveEvent(funnel_move(200))  # auf 20 %
        f.mouseReleaseEvent(funnel_move(200))
        assert f._drag is None
        assert abs(f.start - 2000.0) < 20
        assert f.end is None  # rechts unangetastet, weiter klebend
        assert changes

    def test_drag_right_handle_fixes_and_sticks_again(self, qtbot):
        f, _changes = self.make(qtbot)
        f.mousePressEvent(funnel_press(1000))  # rechter Griff
        f.mouseMoveEvent(funnel_move(500))  # in die Vergangenheit ziehen
        assert f.end is not None and abs(f.end - 5000.0) < 20  # fester Zeitpunkt

        f.set_duration(12000.0)  # Dauer wächst -> festes Ende bleibt stehen
        assert f.end is not None and abs(f.end - 5000.0) < 20

        f.mouseMoveEvent(funnel_move(1000))  # wieder ganz nach rechts
        assert f.end is None  # klebt wieder an der Live-Kante
        f.mouseReleaseEvent(funnel_move(1000))

    def test_sticky_end_follows_duration(self, qtbot):
        f, changes = self.make(qtbot)
        assert f.effective_end() == 10000.0
        f.set_duration(11000.0)
        assert f.effective_end() == 11000.0
        assert changes[-1] == (0.0, None)  # Wachstum wurde gemeldet

    def test_align_methods_and_future_end(self, qtbot):
        f, changes = self.make(qtbot)
        f.align_start(2000.0)
        assert f.start == 2000.0 and changes[-1] == (2000.0, None)
        f.align_end(12000.0)  # Sendungsende hinter der Live-Kante (Zukunft)
        assert f.end == 12000.0
        assert f.effective_end() == 12000.0
        f.set_duration(11000.0)  # Dauer wächst -> festes Zukunfts-Ende bleibt
        assert f.end == 12000.0
        f.align_start(11990.0)  # Start wird gegen das Ende geklemmt
        assert f.start <= f.effective_end() - f._min_span()

    def test_min_span_clamps(self, qtbot):
        f, _changes = self.make(qtbot)
        f.mousePressEvent(funnel_press(1000))
        f.mouseMoveEvent(funnel_move(0))  # rechten Griff ueber den linken ziehen
        assert f.end is not None and f.end >= f.start + f._min_span()
        f.mouseReleaseEvent(funnel_move(0))
        f.mousePressEvent(funnel_press(0))
        f.mouseMoveEvent(funnel_move(1000))  # linken Griff ueber den rechten
        assert f.start <= f.effective_end() - f._min_span()
        f.mouseReleaseEvent(funnel_move(1000))

    def test_rolling_default_until_user_adjusts(self, qtbot):
        """Ohne Nutzereingriff folgt der Ausschnitt rollierend der letzten Stunde,
        auch wenn die Checkbox schon vor der ersten echten Dauer aktiv war."""
        from mediathek_capture.gui.player.controls import ZoomFunnelWidget

        f = ZoomFunnelWidget()
        qtbot.addWidget(f)
        f.resize(1001, f.FUNNEL_H)
        f.reset_default()  # ohne Dauer: Ausschnitt 0..0, klebend
        assert f.start == 0.0
        f.set_duration(30.0)  # früher mpv-Puffer, noch keine Timeshift-Dauer
        assert f.start == 0.0
        f.set_duration(10000.0)  # echte Dauer -> letzte Stunde
        assert f.start == 10000.0 - 3600.0
        assert f.end is None
        f.set_duration(11000.0)  # rolliert weiter mit
        assert f.start == 11000.0 - 3600.0

        f.align_start(5000.0)  # Nutzereingriff fixiert den Ausschnitt
        f.set_duration(12000.0)
        assert f.start == 5000.0

    def test_ignores_without_duration_and_paints(self, qtbot):
        from mediathek_capture.gui.player.controls import ZoomFunnelWidget

        f = ZoomFunnelWidget()
        qtbot.addWidget(f)
        f.resize(1001, f.FUNNEL_H)
        f.mousePressEvent(funnel_press(500))  # keine Dauer -> no-op
        assert f._drag is None
        assert f._x_for(5.0) == 0  # ohne Dauer keine Abbildung
        f.resize(1, f.FUNNEL_H)
        assert f._t_for(0) == 0.0  # degenerierte Breite
        f.resize(1001, f.FUNNEL_H)
        assert not f.grab().isNull()  # leerer Paint-Pfad
        f.set_duration(0.0)  # <= 0 wird ignoriert
        f.set_duration(1000.0)
        f.set_duration(1000.0)  # unveraendert -> no-op
        f.mouseMoveEvent(funnel_move(500))  # Move ohne Drag -> no-op
        assert not f.grab().isNull()


class TestTransportBar:
    def test_wiring_and_time_label(self, qtbot, fake_mpv):
        player = mw.MpvWidget()
        qtbot.addWidget(player)
        bar = TransportBar(player)
        qtbot.addWidget(bar)
        backend = fake_mpv.instances[0]
        player.play('x')

        bar.play_btn.click()
        assert backend.pause is True

        # Signale aus dem Player aktualisieren Timeline und Label
        player.duration_changed.emit(120.0)
        player.position_changed.emit(60.0)
        qtbot.waitUntil(lambda: bar.timeline.position == 60.0, timeout=1000)
        assert '0:01:00.000 / 0:02:00.000' == bar.time_label.text()

        # Buttons: -5s/+5s und Frame-Steps
        for btn_text in ('-5s', '+5s', '◀|', '|▶'):
            for btn in bar.findChildren(type(bar.play_btn)):
                if btn.text() == btn_text:
                    btn.click()
        assert (-5, 'relative') in backend.seeks
        assert (5, 'relative') in backend.seeks
        assert ('frame-back-step',) in backend.commands
        assert ('frame-step',) in backend.commands

        # Timeline-Klick führt zu absolutem Seek
        bar.timeline.set_duration(120.0)
        bar.timeline.resize(120, 36)
        bar.timeline.mousePressEvent(press_at(bar.timeline, 60))
        assert any(ref == 'absolute' for _, ref in backend.seeks)

    def test_extra_timeline_and_duration_signal(self, qtbot, fake_mpv):
        player = mw.MpvWidget()
        qtbot.addWidget(player)
        bar = TransportBar(player)
        qtbot.addWidget(bar)
        extra = TimelineWidget()
        qtbot.addWidget(extra)
        bar.timelines.append(extra)
        durations = []
        bar.duration_updated.connect(durations.append)

        player.duration_changed.emit(120.0)
        player.position_changed.emit(60.0)
        qtbot.waitUntil(lambda: extra.position == 60.0, timeout=1000)
        assert extra.duration == 120.0
        assert durations == [120.0]

    def test_mute_and_fullscreen_buttons(self, qtbot, fake_mpv):
        player = mw.MpvWidget()
        qtbot.addWidget(player)
        bar = TransportBar(player)
        qtbot.addWidget(bar)
        backend = fake_mpv.instances[0]

        bar.mute_btn.click()
        assert backend.mute is True

        toggles = []
        bar.fullscreen_toggled.connect(lambda: toggles.append(True))
        bar.fullscreen_btn.click()
        assert toggles == [True]


class TestFinalGaps:
    def test_preload_loads_real_library(self, tmp_path, monkeypatch):
        """Erfolgspfad: eine echte ladbare Bibliothek wird vorgeladen."""
        libdir = tmp_path / 'libmpv'
        libdir.mkdir()
        import ctypes.util as cu

        libc = cu.find_library('c')
        # ldconfig liefert den SONAME; die Datei liegt im Standardpfad
        (libdir / 'libecht.so.6').symlink_to(f'/lib/x86_64-linux-gnu/{libc}')
        monkeypatch.setattr(app_mod, 'data_dir', lambda: tmp_path)
        app_mod._preload_local_syslibs()

    def test_timeline_click_on_one_pixel_widget(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(1, 36)
        tl.set_duration(100.0)
        seeks = []
        tl.seek_requested.connect(seeks.append)
        tl.mousePressEvent(press_at(tl, 0))
        assert seeks == [0.0]

    def test_timeline_paint_without_marks_and_only_out(self, qtbot):
        tl = TimelineWidget()
        qtbot.addWidget(tl)
        tl.resize(100, 36)
        tl.set_duration(50.0)
        assert not tl.grab().isNull()  # keine Marker
        tl.set_marks(None, 40.0)
        assert not tl.grab().isNull()  # nur Out-Marker
