"""Tests für das PlayerPanel (Video + Transport + Schnittleiste)."""

import pytest

from mediathek_capture.gui.player import mpv_widget as mw
from mediathek_capture.gui.player import panel as panel_mod
from mediathek_capture.gui.player.panel import PlayerPanel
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
def panel(qtbot, gui_services, fake_mpv, monkeypatch):
    monkeypatch.setattr(panel_mod, 'run_bg', sync_run_bg)
    p = PanelUnderTest(gui_services)
    _record_status(p)
    qtbot.addWidget(p)
    return p


class PanelUnderTest(PlayerPanel):
    """Deklariert die dynamischen Testattribute für ty."""

    test_session: object
    status_log: list


def qtbot_pump(widget) -> None:
    """Queued-Verbindungen (Signale aus dem mpv-Thread) abarbeiten."""
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.processEvents()


def _record_status(p: PanelUnderTest) -> None:
    p.status_log = []
    p.status_message.connect(p.status_log.append)


@pytest.fixture
def cut_panel(qtbot, gui_services, fake_mpv, monkeypatch, segment_files):
    """PlayerPanel mit echter Mini-Session (reale ffmpeg-Verarbeitung)."""
    monkeypatch.setattr(panel_mod, 'run_bg', sync_run_bg)
    p = PanelUnderTest(gui_services)
    _record_status(p)
    qtbot.addWidget(p)
    p.test_session = make_media_session(
        gui_services.store, zdf_channel(), segment_files, audio=False
    )
    return p


class TestPlayerPanel:
    def test_construction_bundles_player_and_transport(self, panel):
        assert panel.player.available
        assert panel.transport.player is panel.player

    def test_play_file_resets_cut_context(self, panel, fake_mpv):
        panel.session_id = 'alt'
        panel.mark_in = 1.0
        panel.play_file('/x/film.mkv')
        assert fake_mpv.instances[0].played[-1] == '/x/film.mkv'
        assert panel.session_id is None and panel.mark_in is None

    def test_mpv_style_shortcuts(self, panel, fake_mpv):
        from PySide6.QtGui import QShortcut

        backend = fake_mpv.instances[0]
        panel.player.play('x')
        keys = {sc.key().toString(): sc for sc in panel.findChildren(QShortcut)}

        keys['Left'].activated.emit()
        keys['Right'].activated.emit()
        keys['Up'].activated.emit()
        keys['Down'].activated.emit()
        assert backend.seeks == [
            (-5, 'relative'),
            (5, 'relative'),
            (60, 'relative'),
            (-60, 'relative'),
        ]

        keys['M'].activated.emit()
        assert backend.mute is True
        keys['0'].activated.emit()
        assert backend.volume == 102
        keys['9'].activated.emit()
        assert backend.volume == 100

        toggles, exits = [], []
        panel.fullscreen_toggled.connect(lambda: toggles.append(True))
        panel.fullscreen_exit_requested.connect(lambda: exits.append(True))
        keys['F'].activated.emit()
        keys['Esc'].activated.emit()
        assert toggles == [True] and exits == [True]

    def test_shortcuts_ignored_while_typing(self, panel, fake_mpv, monkeypatch):
        from PySide6.QtGui import QShortcut

        backend = fake_mpv.instances[0]
        backend.time_pos = 1.0
        monkeypatch.setattr(panel, 'focusWidget', lambda: panel.cut_bar.name_edit)
        keys = {sc.key().toString(): sc for sc in panel.findChildren(QShortcut)}
        keys['I'].activated.emit()
        assert panel.mark_in is None  # Textfeld hat Fokus, Shortcut ignoriert

    def test_fullscreen_button_reaches_panel_signal(self, panel):
        toggles = []
        panel.fullscreen_toggled.connect(lambda: toggles.append(True))
        panel.transport.fullscreen_btn.click()
        assert toggles == [True]

    def test_maximize_button_reaches_panel_signal(self, panel):
        toggles = []
        panel.maximize_toggled.connect(lambda: toggles.append(True))
        panel.transport.maximize_btn.click()
        assert toggles == [True]

    def test_video_click_focuses_player(self, panel, qtbot):
        panel.show()
        panel.player.clicked.emit()  # kommt real aus dem mpv-Input-Binding
        qtbot.waitUntil(panel.player.hasFocus, timeout=1000)

    def test_double_click_on_video_toggles_fullscreen(self, panel):
        toggles = []
        panel.fullscreen_toggled.connect(lambda: toggles.append(True))
        panel.player.double_clicked.emit()
        assert toggles == [True]

    def test_set_video_only_hides_controls(self, panel):
        panel.set_video_only(True)
        assert not panel.transport.isVisibleTo(panel)
        assert not panel.cut_bar.isVisibleTo(panel)
        assert panel._layout.contentsMargins().left() == 0  # randlos bis zum Bildschirmrand
        panel.set_video_only(False)
        assert panel.transport.isVisibleTo(panel)
        assert panel.cut_bar.isVisibleTo(panel)
        assert panel._layout.contentsMargins().left() == 4

    def test_play_live_upgrades_to_timeshift(self, panel, fake_mpv, gui_services):
        from mediathek_capture.gui.player.modes import PlayerMode
        from mediathek_capture.gui.player.timemap import TimeshiftMapper

        states = []
        panel.live_state_changed.connect(states.append)
        panel.play_live(zdf_channel())

        backend = fake_mpv.instances[0]
        # Der Livestream läuft ungestört weiter, kein automatischer Wechsel
        assert backend.played == [zdf_channel().master_url]
        assert panel.mode is PlayerMode.TIMESHIFT
        assert not panel._timeshift_playing
        assert panel.transport.position_offset > 0  # Playhead an der Live-Kante
        assert states == [True]  # LIVE -> TIMESHIFT bleibt "läuft"
        assert panel.cut_bar.live_row.isVisibleTo(panel)
        assert not panel.cut_bar.export_row.isVisibleTo(panel)
        assert isinstance(panel.transport.timeline.mapper, TimeshiftMapper)
        assert panel._refresh_timer.isActive()
        assert 'Timeshift bereit' in panel.status_log[-1]
        # Audio-Combo wurde aus der Master-Playlist (FakeCdn: Deutsch/de) befüllt
        labels = [
            panel.cut_bar.audio_box.itemText(i) for i in range(panel.cut_bar.audio_box.count())
        ]
        assert any('de' in text for text in labels)

        panel.stop_live()
        assert panel.mode is PlayerMode.IDLE
        assert states == [True, False]
        assert not panel._refresh_timer.isActive()
        assert panel.transport.position_offset == 0.0
        assert 'stop' in backend.commands

    def test_timeline_seek_switches_to_timeshift_playlist(self, panel, fake_mpv):
        panel.play_live(zdf_channel())
        backend = fake_mpv.instances[0]
        source = panel._timeshift
        assert source is not None

        # Seek in die Vergangenheit öffnet ein Playlist-Fenster ab kurz vor
        # dem Ziel (schnelles Öffnen statt Probing am 12-h-Anfang)
        panel.transport.timeline.seek_requested.emit(42.0)
        assert panel._timeshift_playing
        assert backend.played[-1].endswith('.m3u8') and 'timeshift' in backend.played[-1]
        offset = panel.transport.position_offset
        assert offset == 12.0  # int((42-30)/4)*4 bei 4-s-Segmenten
        assert float(backend.start) + offset == 42.0
        assert 'Öffne Timeshift' in panel.status_log[-1]
        panel.player.position_changed.emit(30.0)  # erster Frame leert den Status
        qtbot_pump(panel)
        assert panel.status_log[-1] == ''
        panel.player.position_changed.emit(31.0)  # weitere Frames ändern nichts
        qtbot_pump(panel)
        assert panel.status_log[-1] == ''

        # weiterer Seek in der Playlist ist ein normaler mpv-Seek (Fenster-Koordinaten)
        panel.transport.timeline.seek_requested.emit(50.0)
        assert (50.0 - offset, 'absolute') in backend.seeks

        # Seek VOR das Fenster fenstert neu
        panel.transport.timeline.seek_requested.emit(5.0)
        assert panel.transport.position_offset == 0.0
        assert float(backend.start) == 5.0

        # Seek an die Live-Kante wechselt zurück zum echten Livestream
        panel.transport.timeline.seek_requested.emit(source.duration_s - 5)
        assert not panel._timeshift_playing
        assert backend.played[-1] == zdf_channel().master_url
        assert 'Live-Kante' in panel.status_log[-1]

    def test_timeline_seek_near_live_stays_live(self, panel, fake_mpv):
        panel.play_live(zdf_channel())
        backend = fake_mpv.instances[0]
        source = panel._timeshift
        assert source is not None
        plays_before = len(backend.played)
        panel.transport.timeline.seek_requested.emit(source.duration_s - 5)
        assert len(backend.played) == plays_before  # läuft bereits live -> no-op
        assert not panel._timeshift_playing

    def test_relative_seek_into_past_switches_to_playlist(self, panel, fake_mpv):
        panel.play_live(zdf_channel())
        backend = fake_mpv.instances[0]
        backend.time_pos = 2.0  # mpv-Puffer der Live-URL: 2 s

        # kleiner Rücksprung bleibt im mpv-Puffer
        panel._seek_relative(-1)
        assert (-1, 'relative') in backend.seeks
        assert not panel._timeshift_playing

        # Rücksprung vor den Streamstart wechselt auf die Timeshift-Playlist
        target = panel._current_pos() - 600
        panel._seek_relative(-600)
        assert panel._timeshift_playing
        assert 'timeshift' in backend.played[-1]
        offset = panel.transport.position_offset
        assert abs(offset + float(backend.start) - target) < 0.5

        # in der Playlist ist ein relativer Sprung ein absoluter mpv-Seek
        backend.time_pos = 100.0
        panel._seek_relative(-5)
        assert (95.0, 'absolute') in backend.seeks  # Fenster-Versatz kürzt sich raus

        # Rücksprung vor das Fenster fenstert neu (kleinerer Versatz)
        backend.time_pos = 3.0
        panel._seek_relative(-600)
        assert panel.transport.position_offset < offset

    def test_relative_seek_clamps_at_start(self, panel, fake_mpv):
        panel.play_live(zdf_channel())
        backend = fake_mpv.instances[0]
        panel.transport.timeline.seek_requested.emit(5.0)  # Fenster ab 0
        assert panel.transport.position_offset == 0.0
        backend.time_pos = 3.0
        panel._seek_relative(-60)  # vor den Anfang -> auf 0 geklemmt
        assert (0.0, 'absolute') in backend.seeks

    def test_relative_seek_without_timeshift_passthrough(self, panel, fake_mpv):
        panel.player.play('x')
        panel._seek_relative(5)
        assert (5, 'relative') in fake_mpv.instances[0].seeks

    def test_marks_use_timeline_coordinates_with_offset(self, panel, fake_mpv):
        panel.play_live(zdf_channel())
        backend = fake_mpv.instances[0]
        backend.time_pos = 10.0
        offset = panel.transport.position_offset
        panel.set_in()
        assert panel.mark_in == 10.0 + offset  # Timeline- statt mpv-Koordinaten

    def test_timeshift_unavailable_falls_back_to_live(self, panel, fake_mpv, monkeypatch):
        from mediathek_capture.gui.player.modes import PlayerMode
        from mediathek_capture.preview.timeshift import TimeshiftUnavailable

        async def boom(*a, **kw):
            raise TimeshiftUnavailable('kein Zeitanker')

        monkeypatch.setattr(panel_mod, 'build_timeshift', boom)
        panel.play_live(zdf_channel())
        assert panel.mode is PlayerMode.LIVE
        assert 'Timeshift nicht verfügbar' in panel.status_log[-1]
        assert fake_mpv.instances[0].played[-1] == zdf_channel().master_url

    def test_timeshift_discarded_after_stop(self, panel, monkeypatch):
        """Baut der Timeshift fertig, nachdem gestoppt wurde, wird er verworfen."""
        from mediathek_capture.gui.player.modes import PlayerMode

        real_build = panel_mod.build_timeshift

        async def build_then_pretend_stopped(*a, **kw):
            source = await real_build(*a, **kw)
            panel._live_channel = None  # Nutzer hat inzwischen gestoppt
            return source

        monkeypatch.setattr(panel_mod, 'build_timeshift', build_then_pretend_stopped)
        panel.play_live(zdf_channel())
        assert panel.mode is PlayerMode.LIVE  # kein Umschalten auf TIMESHIFT
        assert panel._timeshift is None

    def test_refresh_timeshift_extends_duration(self, panel, gui_services):
        import asyncio

        panel.play_live(zdf_channel())
        source = panel._timeshift
        assert source is not None
        old_duration = source.duration_s
        gui_services.cdn.advance(5)
        asyncio.run(panel._refresh_timeshift())
        assert panel._timeshift is not None
        assert panel._timeshift.duration_s == old_duration + 5 * 4
        assert panel.transport.min_duration == panel._timeshift.duration_s

    def test_refresh_while_playing_playlist_keeps_offset(self, panel, gui_services):
        import asyncio

        panel.play_live(zdf_channel())
        panel.transport.timeline.seek_requested.emit(42.0)  # auf die Playlist wechseln
        assert panel._timeshift_playing
        offset = panel.transport.position_offset
        gui_services.cdn.advance(2)
        asyncio.run(panel._refresh_timeshift())
        assert panel.transport.position_offset == offset  # kein Neu-Ankern nötig

    def test_cache_checkbox_persists_setting(self, panel, gui_services, monkeypatch):
        saved = []
        monkeypatch.setattr(
            'mediathek_capture.gui.services.save_config', lambda cfg: saved.append(cfg)
        )
        assert not panel.cut_bar.cache_check.isChecked()  # Default aus
        panel.cut_bar.cache_check.setChecked(True)
        assert gui_services.cfg.timeshift_cache
        assert saved  # Einstellung wurde persistiert
        panel.cut_bar.cache_check.setChecked(False)
        assert not gui_services.cfg.timeshift_cache

    def test_refresh_prefetches_into_cache_and_colors_timeline(self, panel, gui_services):
        import asyncio

        gui_services.cfg.timeshift_cache = True
        panel.play_live(zdf_channel())
        assert panel._timeshift is not None
        asyncio.run(panel._refresh_timeshift())

        # Segmente liegen im kanalweisen Cache ...
        cache_segs = gui_services.timeshift_cache.store.load_segments('zdf', 'video')
        assert cache_segs and all(s.state == 'done' for s in cache_segs.values())
        # ... und die Timeline hinterlegt den gecachten Bereich
        assert panel.transport.timeline.downloaded_ranges

    def test_refresh_tolerates_cache_errors(self, panel, gui_services, monkeypatch):
        import asyncio

        gui_services.cfg.timeshift_cache = True
        panel.play_live(zdf_channel())

        async def boom(*a, **kw):
            raise RuntimeError('Cache kaputt')

        monkeypatch.setattr(gui_services.timeshift_cache, 'prefetch', boom)
        asyncio.run(panel._refresh_timeshift())  # Wiedergabe läuft weiter

    def test_zoom_checkbox_toggles_and_persists(self, panel, gui_services, monkeypatch):
        saved = []
        monkeypatch.setattr(
            'mediathek_capture.gui.services.save_config', lambda cfg: saved.append(cfg)
        )
        assert not panel.zoom_timeline.isVisibleTo(panel)
        panel.cut_bar.zoom_check.setChecked(True)
        assert gui_services.cfg.timeshift_zoom
        assert saved
        assert panel.zoom_timeline.isVisibleTo(panel)
        assert panel.zoom_funnel.isVisibleTo(panel)
        panel.cut_bar.zoom_check.setChecked(False)
        assert not panel.zoom_timeline.isVisibleTo(panel)
        assert not gui_services.cfg.timeshift_zoom

    def test_zoom_timeline_mirrors_data_and_view(self, panel, gui_services, monkeypatch):
        from datetime import datetime, timedelta

        from mediathek_capture.models import EpgEntry

        now = datetime.now().astimezone()

        async def fake_get_day(client, monitor, channel, day, force=False):
            return [
                EpgEntry(
                    provider='zdf',
                    channel_id='zdf',
                    start=now - timedelta(minutes=10),
                    end=now + timedelta(minutes=20),
                    title='Sendung',
                )
            ]

        monkeypatch.setattr(gui_services.epg_cache, 'get_day', fake_get_day)
        panel.play_live(zdf_channel())
        panel.cut_bar.zoom_check.setChecked(True)

        main_tl, zoom_tl = panel.transport.timeline, panel.zoom_timeline
        assert zoom_tl.duration == main_tl.duration
        assert zoom_tl.epg_blocks == main_tl.epg_blocks
        assert zoom_tl.mapper is not None and type(zoom_tl.mapper) is type(main_tl.mapper)
        # Default-Ausschnitt: letzte Stunde, Ende klebend an der Dauer
        v0, v1 = zoom_tl._view_range()
        assert v1 == main_tl.duration
        assert abs((v1 - v0) - min(3600.0, main_tl.duration)) < 1.0
        assert panel.zoom_funnel.end is None

    def test_zoom_seek_routes_through_timeshift(self, panel, fake_mpv):
        panel.play_live(zdf_channel())
        panel.cut_bar.zoom_check.setChecked(True)
        backend = fake_mpv.instances[0]
        panel.zoom_timeline.seek_requested.emit(42.0)
        assert panel._timeshift_playing
        assert 'timeshift' in backend.played[-1]

    def test_zoom_sticky_end_grows_with_refresh(self, panel, gui_services):
        import asyncio

        panel.play_live(zdf_channel())
        panel.cut_bar.zoom_check.setChecked(True)
        end_before = panel.zoom_funnel.effective_end()
        gui_services.cdn.advance(5)
        asyncio.run(panel._refresh_timeshift())
        assert panel.zoom_funnel.effective_end() == end_before + 5 * 4
        assert panel.zoom_timeline._view_range()[1] == panel.zoom_funnel.effective_end()

    def test_epg_arrow_aligns_zoom_and_future_shrinks(self, panel, gui_services):
        import asyncio

        panel.play_live(zdf_channel())
        panel.cut_bar.zoom_check.setChecked(True)
        duration = panel.transport.timeline.duration

        # Pfeil-Klick (Signal) richtet das Zoom-Ende auf ein Sendungsende in
        # der Zukunft aus; der Sichtbereich reicht dann hinter die Live-Kante
        panel.zoom_timeline.zoom_align_end.emit(duration + 40.0)
        assert panel.zoom_funnel.end == duration + 40.0
        assert panel.zoom_timeline._view_range()[1] == duration + 40.0

        # mit wachsender Verfügbarkeit schrumpft der Zukunftsbereich
        gui_services.cdn.advance(5)
        asyncio.run(panel._refresh_timeshift())
        assert panel.transport.timeline.duration == duration + 20.0
        assert panel.zoom_funnel.end == duration + 40.0  # Ausrichtung bleibt

        # Anfang ausrichten
        panel.zoom_timeline.zoom_align_start.emit(42.0)
        assert panel.zoom_funnel.start == 42.0

    def test_epg_arrow_ignored_without_zoom(self, panel):
        panel.play_live(zdf_channel())
        start_before = panel.zoom_funnel.start
        end_before = panel.zoom_funnel.end
        panel.transport.timeline.zoom_align_start.emit(42.0)  # Zoom aus -> no-op
        panel.transport.timeline.zoom_align_end.emit(84.0)
        assert panel.zoom_funnel.start == start_before
        assert panel.zoom_funnel.end == end_before

    def test_video_only_hides_zoom_and_restores(self, panel):
        panel.cut_bar.zoom_check.setChecked(True)
        panel.set_video_only(True)
        assert not panel.zoom_timeline.isVisibleTo(panel)
        assert not panel.zoom_funnel.isVisibleTo(panel)
        panel.set_video_only(False)
        assert panel.zoom_timeline.isVisibleTo(panel)  # Checkbox ist noch an
        panel.cut_bar.zoom_check.setChecked(False)
        panel.set_video_only(True)
        panel.set_video_only(False)
        assert not panel.zoom_timeline.isVisibleTo(panel)  # Checkbox aus -> bleibt weg

    def test_refresh_without_source_is_noop(self, panel):
        import asyncio

        asyncio.run(panel._refresh_timeshift())  # kein Timeshift aktiv -> no-op

    def test_goto_live_edge_returns_to_live_stream(self, panel, fake_mpv):
        panel._goto_live_edge()  # ohne Timeshift -> no-op
        panel.play_live(zdf_channel())
        backend = fake_mpv.instances[0]
        panel.transport.timeline.seek_requested.emit(42.0)  # in die Vergangenheit
        assert panel._timeshift_playing
        panel.cut_bar.live_edge_btn.click()
        assert not panel._timeshift_playing
        assert backend.played[-1] == zdf_channel().master_url
        assert panel.transport.position_offset > 0

    def test_epg_blocks_and_programme_end(self, panel, gui_services, monkeypatch):
        from datetime import datetime, timedelta

        from mediathek_capture.models import EpgEntry

        now = datetime.now().astimezone()

        async def fake_get_day(client, monitor, channel, day, force=False):
            return [
                EpgEntry(
                    provider='zdf',
                    channel_id='zdf',
                    start=now - timedelta(minutes=10),
                    end=now + timedelta(minutes=20),
                    title='Laufende Sendung',
                )
            ]

        monkeypatch.setattr(gui_services.epg_cache, 'get_day', fake_get_day)
        panel.play_live(zdf_channel())
        assert panel._epg_entries  # EPG geladen

        panel.cut_bar.programme_end_btn.click()
        assert panel.cut_bar.until_check.isChecked()
        until = panel.cut_bar.until_datetime()
        assert until is not None
        # QDateTimeEdit hat Minutenauflösung
        assert abs((until - (now + timedelta(minutes=20))).total_seconds()) < 60

    def test_programme_end_without_epg(self, panel):
        panel._until_programme_end()
        assert 'Keine EPG-Daten' in panel.status_log[-1]

    def test_epg_errors_are_tolerated(self, panel, gui_services, monkeypatch):
        async def failing_get_day(*a, **kw):
            raise RuntimeError('EPG kaputt')

        monkeypatch.setattr(gui_services.epg_cache, 'get_day', failing_get_day)
        panel.play_live(zdf_channel())
        assert panel._epg_entries == []
        assert 'Timeshift bereit' in panel.status_log[-1]

    def test_mark_without_mapper_falls_back_to_now(self, panel):
        from datetime import datetime

        panel.mark_in = 42.0  # kein Mapper installiert (IDLE)
        start = panel._recording_start_time()
        assert abs((start - datetime.now().astimezone()).total_seconds()) < 5

    def test_record_uses_mark_in_wall_time(self, panel, monkeypatch):
        from types import SimpleNamespace

        calls = {}

        async def fake_start(channel, start, end=None, quality='best', audio_language=None):
            calls['start'] = start
            return SimpleNamespace(id='S1')

        monkeypatch.setattr(panel.services, 'start_past_recording', fake_start)
        panel.play_live(zdf_channel())
        source = panel._timeshift
        assert source is not None
        panel.mark_in = 42.0
        panel._record_live()
        assert calls['start'] == source.time_at(42.0)

    def test_audio_selection_reaches_player(self, panel, fake_mpv):
        from mediathek_capture.models import Rendition

        panel.cut_bar.set_audio_options([Rendition(kind='audio', language='de', playlist_url='a')])
        panel.cut_bar.audio_box.setCurrentIndex(1)
        assert fake_mpv.instances[0].alang == 'de'

    def test_record_live_creates_recording(self, panel, monkeypatch):
        from datetime import datetime, timedelta
        from types import SimpleNamespace

        calls = {}

        async def fake_start(channel, start, end=None, quality='best', audio_language=None):
            calls.update(
                channel=channel.id, start=start, end=end, quality=quality, audio=audio_language
            )
            return SimpleNamespace(id='S1')

        monkeypatch.setattr(panel.services, 'start_past_recording', fake_start)
        started = []
        panel.recording_started.connect(started.append)

        panel.play_live(zdf_channel())
        panel.cut_bar.quality_box.setCurrentText('720p')
        panel.cut_bar.plus30_btn.click()
        panel._record_live()

        assert calls['channel'] == 'zdf' and calls['quality'] == '720p'
        assert calls['end'] is not None
        delta = calls['end'] - datetime.now().astimezone()
        assert timedelta(minutes=28) < delta < timedelta(minutes=31)
        assert started == ['S1']
        assert 'Aufnahme läuft' in panel.status_log[-1]

    def test_record_live_validates_end_time(self, panel, monkeypatch):
        from datetime import datetime, timedelta

        panel.play_live(zdf_channel())
        panel.cut_bar.until_check.setChecked(True)
        from mediathek_capture.gui.player.cut_bar import _to_qdatetime

        panel.cut_bar.until_edit.setDateTime(
            _to_qdatetime(datetime.now().astimezone() - timedelta(hours=1))
        )
        panel._record_live()
        assert 'Endzeit muss nach dem Startpunkt liegen.' in panel.status_log[-1]

    def test_record_live_without_stream(self, panel):
        panel._record_live()
        assert 'Kein Livestream aktiv.' in panel.status_log[-1]

    def test_until_datetime_none_when_unchecked(self, panel):
        assert panel.cut_bar.until_datetime() is None

    def test_av_info_combines_video_and_audio(self, panel, qtbot):
        infos = []
        panel.av_info_changed.connect(infos.append)
        panel.player.video_info_changed.emit('1280x720')
        qtbot.waitUntil(lambda: bool(infos) and infos[-1] == '1280x720', timeout=1000)
        panel.player.audio_info_changed.emit('aac 48 kHz stereo')
        qtbot.waitUntil(lambda: infos[-1] == '1280x720, aac 48 kHz stereo', timeout=1000)
        panel.player.video_info_changed.emit('')
        qtbot.waitUntil(lambda: infos[-1] == 'aac 48 kHz stereo', timeout=1000)


class TestPanelCut:
    def test_load_session_builds_preview_and_keyframes(self, cut_panel, fake_mpv):
        p = cut_panel
        p.load_session(p.test_session.id)
        assert p.preview_path and p.preview_path.exists()
        assert p.keyframes
        assert fake_mpv.instances[0].played[-1] == str(p.preview_path)
        assert 'Keyframes' in p.cut_bar.info.text()

    def test_marks_and_snap_info(self, cut_panel, fake_mpv):
        p = cut_panel
        p.load_session(p.test_session.id)
        backend = fake_mpv.instances[0]

        backend.time_pos = 1.2
        p.set_in()
        assert p.mark_in == 1.2
        backend.time_pos = 3.0
        p.set_out()
        assert p.mark_out == 3.0
        assert 'Keyframe-Cut beginnt' in p.cut_bar.snap_label.text()

        p._goto(None)  # kein Marker -> no-op
        p._goto(p.mark_in)
        assert (1.2, 'absolute') in backend.seeks

    def test_export_requires_preview_and_marks(self, cut_panel):
        p = cut_panel
        p._export()
        assert 'Keine Vorschau' in p.status_log[-1]
        p.load_session(p.test_session.id)
        p._export()
        assert 'In- und Out-Punkt' in p.status_log[-1]

    def test_keyframe_cut_export(self, cut_panel):
        p = cut_panel
        p.load_session(p.test_session.id)
        p.mark_in, p.mark_out = 0.5, 2.5
        p.cut_bar.name_edit.setText('schnitt-test')
        p._export()
        out = p.services.store.path(p.test_session.id) / 'export' / 'schnitt-test.mkv'
        assert out.exists()
        assert 'Fertig' in p.status_log[-1]

    def test_smart_cut_export_default_name(self, cut_panel):
        p = cut_panel
        p.load_session(p.test_session.id)
        p.mark_in, p.mark_out = 0.7, 2.2
        p.cut_bar.smart_check.setChecked(True)
        p._export()
        assert 'Fertig' in p.status_log[-1]

    def test_cut_error_is_shown(self, cut_panel, monkeypatch):
        from mediathek_capture.ffmpeg.runner import FfmpegError

        p = cut_panel
        p.load_session(p.test_session.id)
        p.mark_in, p.mark_out = 0.5, 2.0

        async def boom(*a, **kw):
            raise FfmpegError(1, 'kaputt')

        monkeypatch.setattr(panel_mod, 'keyframe_cut', boom)
        p._export()
        assert 'fehlgeschlagen' in p.status_log[-1]

    def test_shortcuts_trigger_player(self, cut_panel, fake_mpv):
        p = cut_panel
        p.load_session(p.test_session.id)
        backend = fake_mpv.instances[0]
        backend.time_pos = 1.0
        from PySide6.QtGui import QShortcut

        keys = {sc.key().toString(): sc for sc in p.findChildren(QShortcut)}
        keys['I'].activated.emit()
        assert p.mark_in == 1.0
        backend.time_pos = 2.0
        keys['O'].activated.emit()
        assert p.mark_out == 2.0
        keys[','].activated.emit()
        keys['.'].activated.emit()
        assert ('frame-back-step',) in backend.commands
        keys['Space'].activated.emit()
        assert backend.pause is True

    def test_snap_info_without_keyframes(self, cut_panel):
        p = cut_panel
        p.keyframes = []
        p.mark_in = 1.0
        p._update_labels()
        assert p.cut_bar.snap_label.text() == ''

    def test_session_mapper_from_wall_time(self, cut_panel):
        from datetime import datetime, timezone

        from mediathek_capture.gui.player.timemap import FixedStartMapper, NoMapper

        p = cut_panel
        p.load_session(p.test_session.id)
        assert isinstance(p.transport.timeline.mapper, NoMapper)  # keine wall_time gesetzt

        start = datetime(2026, 7, 3, 20, 15, 0, tzinfo=timezone.utc)
        segs = p.services.store.load_segments(p.test_session.id, 'video')
        for i, n in enumerate(sorted(segs)):
            segs[n].wall_time = start.replace(second=i)
        p.services.store.save_segments(p.test_session.id, 'video', segs)
        p.load_session(p.test_session.id)
        mapper = p.transport.timeline.mapper
        assert isinstance(mapper, FixedStartMapper)
        assert mapper.start_time == start
