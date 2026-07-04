"""Tests für die MainWindow-Verdrahtung."""

import asyncio

import pytest

from mediathek_capture.gui import main_window as mwin_mod
from mediathek_capture.gui.main_window import MainWindow
from mediathek_capture.gui.player import mpv_widget as mw
from mediathek_capture.gui.player import panel as panel_mod
from mediathek_capture.scheduler.ntp import NtpStatus
from tests.conftest import zdf_channel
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
    monkeypatch.setattr(panel_mod, 'run_bg', sync_run_bg)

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
        assert titles == ['Programm (EPG)', 'Suche', 'Aufnahmen', 'Timer']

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

    def test_open_cut_loads_into_panel(self, window, monkeypatch):
        loaded = []
        monkeypatch.setattr(window.player_panel, 'load_session', loaded.append)
        window._open_cut('session-1')
        assert loaded == ['session-1']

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

    def test_player_fullscreen_roundtrip(self, window):
        from PySide6.QtCore import Qt

        assert not window.player_dock.isFloating()
        window._toggle_player_fullscreen()
        assert window.player_dock.isFloating()
        assert window.player_dock.windowState() & Qt.WindowState.WindowFullScreen
        window._toggle_player_fullscreen()
        assert not window.player_dock.isFloating()  # vorheriger Zustand wiederhergestellt
        assert not (window.player_dock.windowState() & Qt.WindowState.WindowFullScreen)

    def test_fullscreen_signals_wired_and_idempotent(self, window):
        window._set_player_fullscreen(False)  # bereits aus -> no-op
        window.player_panel.fullscreen_toggled.emit()
        assert window._player_fullscreen
        window.player_panel.fullscreen_exit_requested.emit()
        assert not window._player_fullscreen

    def test_close_event_shuts_down(self, window, fake_mpv):
        window.close()
        assert fake_mpv.instances[0].terminated
