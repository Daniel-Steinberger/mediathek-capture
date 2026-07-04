"""Tests für MainWindow-Verdrahtung und die Schnitt-Ansicht (CutView)."""

import asyncio

import pytest

from mediathek_capture.gui import main_window as mwin_mod
from mediathek_capture.gui.main_window import MainWindow
from mediathek_capture.gui.player import mpv_widget as mw
from mediathek_capture.gui.views import cut_view as cut_mod
from mediathek_capture.scheduler.ntp import NtpStatus
from tests.conftest import zdf_channel
from tests.test_ffmpeg import make_media_session
from tests.test_gui_player import FakeMpv
from tests.test_gui_views import sync_run_bg


@pytest.fixture
def fake_mpv(monkeypatch):
    FakeMpv.instances.clear()
    monkeypatch.setattr(mw, 'MPV_AVAILABLE', True)
    monkeypatch.setattr(mw, 'mpv', type('m', (), {'MPV': FakeMpv}))
    return FakeMpv


@pytest.fixture
def window(qtbot, gui_services, fake_mpv, monkeypatch):
    monkeypatch.setattr(mwin_mod, 'run_bg', sync_run_bg)
    monkeypatch.setattr(cut_mod, 'run_bg', sync_run_bg)

    async def fake_ntp_check(self):
        self.status = NtpStatus(offset_s=0.01, checked_at=1.0)
        return self.status

    monkeypatch.setattr(type(gui_services.timer_manager.ntp), 'check', fake_ntp_check)
    win = MainWindow(gui_services)
    qtbot.addWidget(win)
    return win


class TestMainWindow:
    def test_construction_and_tabs(self, window):
        titles = [window.tabs.tabText(i) for i in range(window.tabs.count())]
        assert titles == ['Programm (EPG)', 'Suche', 'Aufnahmen', 'Timer', 'Schnitt']

    def test_dock_float_button_has_tooltip(self, window):
        from PySide6.QtWidgets import QAbstractButton

        btn = window.player_dock.findChild(QAbstractButton, 'qt_dockwidget_floatbutton')
        assert btn is not None
        assert btn.toolTip() == 'Playerfenster lösen'

    def test_tooltip_helper_without_button(self, qtbot):
        from PySide6.QtWidgets import QLabel

        from mediathek_capture.gui.main_window import _tooltip_float_button

        w = QLabel()
        qtbot.addWidget(w)
        _tooltip_float_button(w)  # kein Knopf vorhanden -> no-op

    def test_power_label_shows_status(self, window):
        assert window.power_label.text() == 'Suspend erlaubt'
        window.services.power_status_changed.emit('⏻ wachgehalten (1 Grund)')
        assert window.power_label.text() == '⏻ wachgehalten (1 Grund)'
        assert 'systemd' in window.power_label.toolTip()

    def test_preview_channel(self, window, fake_mpv):
        window._preview_channel(zdf_channel())
        assert fake_mpv.instances[0].played[-1] == zdf_channel().master_url

    def test_preview_without_mpv(self, window):
        window.player.mpv = None
        window._preview_channel(zdf_channel())  # nur Statusmeldung

    def test_record_channel(self, window, gui_services, monkeypatch):
        started = []

        async def fake_start(channel, quality='best', **kw):
            started.append((channel.id, quality))

        monkeypatch.setattr(gui_services, 'start_recording', fake_start)
        window._record_channel(zdf_channel(), '720p')
        assert started == [('zdf', '720p')]
        assert window.tabs.currentWidget() is window.recordings_view

    def test_record_channel_error_shown(self, window, gui_services, monkeypatch):
        async def failing(channel, quality='best', **kw):
            raise RuntimeError('kaputt')

        monkeypatch.setattr(gui_services, 'start_recording', failing)
        window._record_channel(zdf_channel(), 'best')  # Fehler landet in Statusbar

    def test_play_file(self, window, fake_mpv, tmp_path):
        window._play_file(str(tmp_path / 'x.mkv'))
        assert fake_mpv.instances[0].played
        window.player.mpv = None
        window._play_file(str(tmp_path / 'x.mkv'))  # Hinweis statt Absturz

    def test_open_cut_switches_tab(self, window, monkeypatch):
        loaded = []
        monkeypatch.setattr(window.cut_view, 'load_session', loaded.append)
        window._open_cut('session-1')
        assert loaded == ['session-1']
        assert window.tabs.currentWidget() is window.cut_view

    def test_connectivity_labels(self, window):
        window._on_connectivity(False)
        assert 'offline' in window.online_label.text()
        window._on_connectivity(True)
        assert '● online' == window.online_label.text()

    def test_timer_events(self, window):
        for event in ('started', 'done', 'failed', 'missed', 'sonst'):
            window._on_timer_event('j1', event)

    def test_ntp_states(self, window, gui_services):
        checker = gui_services.timer_manager.ntp

        async def scenario(status):
            checker.check = lambda: _completed(status)
            await window._check_ntp()

        def _completed(status):
            fut = asyncio.Future()
            checker.status = status
            fut.set_result(status)
            return fut

        asyncio.run(scenario(NtpStatus(offset_s=0.02, checked_at=1.0)))
        assert 'ok' in window.ntp_label.text()
        asyncio.run(scenario(NtpStatus(offset_s=9.0, checked_at=1.0)))
        assert 'weicht' in window.ntp_label.text()
        asyncio.run(scenario(NtpStatus(offset_s=None, checked_at=1.0, error='x')))
        assert 'nicht erreichbar' in window.ntp_label.text()

    def test_close_event_shuts_down(self, window, fake_mpv):
        window.close()
        assert fake_mpv.instances[0].terminated


@pytest.fixture
def cut_view(qtbot, gui_services, fake_mpv, monkeypatch, segment_files):
    """CutView mit echter Mini-Session (reale ffmpeg-Verarbeitung)."""
    from mediathek_capture.gui.player.controls import TransportBar
    from mediathek_capture.gui.player.mpv_widget import MpvWidget
    from mediathek_capture.gui.views.cut_view import CutView

    class CutViewUnderTest(CutView):
        test_session: object

    monkeypatch.setattr(cut_mod, 'run_bg', sync_run_bg)
    player = MpvWidget()
    qtbot.addWidget(player)
    transport = TransportBar(player)
    qtbot.addWidget(transport)
    view = CutViewUnderTest(gui_services, transport)
    qtbot.addWidget(view)
    session = make_media_session(gui_services.store, zdf_channel(), segment_files, audio=False)
    view.test_session = session
    return view


class TestCutView:
    def test_load_session_builds_preview_and_keyframes(self, cut_view, fake_mpv):
        view = cut_view
        view.load_session(view.test_session.id)
        assert view.preview_path and view.preview_path.exists()
        assert view.keyframes
        assert fake_mpv.instances[0].played[-1] == str(view.preview_path)
        assert 'Keyframes' in view.info.text()

    def test_marks_and_snap_info(self, cut_view, fake_mpv):
        view = cut_view
        view.load_session(view.test_session.id)
        backend = fake_mpv.instances[0]

        backend.time_pos = 1.2
        view.set_in()
        assert view.mark_in == 1.2
        backend.time_pos = 3.0
        view.set_out()
        assert view.mark_out == 3.0
        assert 'Keyframe-Cut beginnt' in view.snap_label.text()

        # In-Punkt hinter Out -> Out wird verworfen
        backend.time_pos = 3.5
        view.set_in()
        assert view.mark_out is None
        # Out vor In -> In wird verworfen
        backend.time_pos = 1.0
        view.set_out()
        assert view.mark_in is None

        view._goto(None)  # kein Marker -> no-op
        view.mark_in = 1.0
        view._goto(view.mark_in)
        assert (1.0, 'absolute') in backend.seeks

    def test_export_requires_preview_and_marks(self, cut_view):
        view = cut_view
        view._export()
        assert 'Keine Vorschau' in view.status.text()
        view.load_session(view.test_session.id)
        view._export()
        assert 'In- und Out-Punkt' in view.status.text()

    def test_keyframe_cut_export(self, cut_view):
        view = cut_view
        view.load_session(view.test_session.id)
        view.mark_in, view.mark_out = 0.5, 2.5
        view.name_edit.setText('schnitt-test')
        view._export()
        out = view.services.store.path(view.test_session.id) / 'export' / 'schnitt-test.mkv'
        assert out.exists()
        assert 'Fertig' in view.status.text()

    def test_smart_cut_export_default_name(self, cut_view):
        view = cut_view
        view.load_session(view.test_session.id)
        view.mark_in, view.mark_out = 0.7, 2.2
        view.smart_check.setChecked(True)
        view._export()
        assert 'Fertig' in view.status.text()

    def test_cut_error_is_shown(self, cut_view, monkeypatch):
        from mediathek_capture.ffmpeg.runner import FfmpegError

        view = cut_view
        view.load_session(view.test_session.id)
        view.mark_in, view.mark_out = 0.5, 2.0

        async def boom(*a, **kw):
            raise FfmpegError(1, 'kaputt')

        monkeypatch.setattr(cut_mod, 'keyframe_cut', boom)
        view._export()
        assert 'fehlgeschlagen' in view.status.text()

    def test_shortcuts_trigger_player(self, cut_view, fake_mpv):
        view = cut_view
        view.load_session(view.test_session.id)
        backend = fake_mpv.instances[0]
        backend.time_pos = 1.0
        from PySide6.QtGui import QShortcut

        keys = {sc.key().toString(): sc for sc in view.findChildren(QShortcut)}
        keys['I'].activated.emit()
        assert view.mark_in == 1.0
        backend.time_pos = 2.0
        keys['O'].activated.emit()
        assert view.mark_out == 2.0
        keys[','].activated.emit()
        keys['.'].activated.emit()
        assert ('frame-back-step',) in backend.commands
        keys['Space'].activated.emit()
        assert backend.pause is True

    def test_snap_info_without_keyframes(self, cut_view):
        view = cut_view
        view.keyframes = []
        view.mark_in = 1.0
        view._update_snap_info()
        assert view.snap_label.text() == ''
