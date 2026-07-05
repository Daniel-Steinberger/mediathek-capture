"""Tests für die MainWindow-Verdrahtung."""

import asyncio

import pytest

from mediathek_capture.gui import main_window as mwin_mod
from mediathek_capture.gui.main_window import MainWindow
from mediathek_capture.gui.player import mpv_widget as mw
from mediathek_capture.gui.player import panel as panel_mod
from mediathek_capture.gui.views import epg_view as epg_mod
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
    # Fokuswechsel (Dock verstecken) kann die Senderliste eine Auswahl
    # emittieren lassen -> EPG-Reload braucht ein synchrones run_bg
    monkeypatch.setattr(epg_mod, 'run_bg', sync_run_bg)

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

    def test_status_and_av_labels_wired(self, window):
        window.player_panel.status_message.emit('Lade EPG ...')
        assert window.activity_label.text() == 'Lade EPG ...'
        window.player_panel.av_info_changed.emit('1280x720, aac 48 kHz stereo')
        assert window.av_label.text() == '1280x720, aac 48 kHz stereo'

    def test_download_progress_mirrored_in_statusbar(self, window):
        sv = window.search_view
        sv.download_progress.emit(0)
        assert window.download_bar.isVisibleTo(window)
        sv.download_progress.emit(42)
        assert window.download_bar.value() == 42
        sv.download_progress.emit(sv.PROGRESS_BUSY)  # Dauer unbekannt
        assert (window.download_bar.minimum(), window.download_bar.maximum()) == (0, 0)
        sv.download_progress.emit(sv.PROGRESS_DONE)
        assert not window.download_bar.isVisibleTo(window)
        assert window.download_bar.maximum() == 100  # Bereich wiederhergestellt
        sv.activity.emit('Download Konzert: 42 %')
        assert window.activity_label.text() == 'Download Konzert: 42 %'

    def test_filter_focus_shortcut_and_escape(self, window):
        from PySide6.QtCore import Qt

        # Suchfeld nimmt den Fokus nur auf Wunsch (kein Tab-/Startfokus)
        assert window.channels_view.filter_edit.focusPolicy() == Qt.FocusPolicy.ClickFocus
        window._focus_channel_filter()  # Strg+F-Handler
        # Esc im Suchfeld gibt den Fokus an den Player zurück (Signal verdrahtet)
        window.channels_view.filter_edit.escape_pressed.emit()

    def _missing_tooltips(self, root):
        from PySide6.QtWidgets import (
            QCheckBox,
            QComboBox,
            QDateTimeEdit,
            QLineEdit,
            QPushButton,
            QSpinBox,
        )

        missing = []
        for cls in (QPushButton, QCheckBox, QComboBox, QLineEdit, QDateTimeEdit, QSpinBox):
            for w in root.findChildren(cls):
                if w.objectName().startswith('qt_'):
                    continue  # Qt-interne Unterelemente (z.B. Spinbox-Editor)
                if not w.toolTip():
                    label = ''
                    for attr in ('text', 'placeholderText', 'currentText'):
                        label = label or str(getattr(w, attr, lambda: '')() or '')
                    missing.append(f'{cls.__name__}({label!r})')
        return missing

    def test_all_controls_have_tooltips(self, window):
        missing = self._missing_tooltips(window)
        for i in range(window.tabs.count()):
            if not window.tabs.tabToolTip(i):
                missing.append(f'Tab({window.tabs.tabText(i)!r})')
        assert missing == [], f'Bedienelemente ohne Tooltip: {missing}'

    def test_timer_dialog_controls_have_tooltips(self, window, gui_services, qtbot):
        from mediathek_capture.gui.views.timers_view import TimerDialog

        dialog = TimerDialog(gui_services)
        qtbot.addWidget(dialog)
        missing = self._missing_tooltips(dialog)
        assert missing == [], f'Timer-Dialog ohne Tooltip: {missing}'

    def test_power_label_shows_status(self, window):
        assert window.power_label.text() == 'Suspend erlaubt'
        window.services.power_status_changed.emit('⏻ wachgehalten (1 Grund)')
        assert window.power_label.text() == '⏻ wachgehalten (1 Grund)'
        assert 'systemd' in window.power_label.toolTip()

    def test_toggle_live_starts_and_stops(self, window, fake_mpv):
        window._toggle_live(zdf_channel())
        assert fake_mpv.instances[0].played[0] == zdf_channel().master_url
        assert 'stoppen' in window.channels_view.live_btn.text()
        window._toggle_live(zdf_channel())  # zweiter Klick stoppt
        assert 'stop' in fake_mpv.instances[0].commands
        assert window.channels_view.live_btn.text() == '▶ Livestream'

    def test_toggle_live_without_mpv(self, window):
        window.player.mpv = None
        window._toggle_live(zdf_channel())  # nur Statusmeldung

    def test_recording_started_switches_tab(self, window):
        window.player_panel.recording_started.emit('s-1')
        assert window.tabs.currentWidget() is window.recordings_view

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

    def test_player_fullscreen_hides_controls(self, window):
        from PySide6.QtCore import Qt

        dock = window.player_dock
        panel = window.player_panel

        window._toggle_player_fullscreen()
        # Panel wandert in ein rahmenloses Top-Level in Bildschirmgröße,
        # Vollbild zeigt nur das Bild (keine Bedienelemente)
        fs = window._fs_window
        assert fs is not None
        assert panel.window() is fs
        assert fs.windowFlags() & Qt.WindowType.FramelessWindowHint
        # echtes WM-Vollbild (verdeckt auch das Desktop-Panel)
        assert fs.windowState() & Qt.WindowState.WindowFullScreen
        assert dock.isHidden()
        assert not panel.transport.isVisibleTo(panel)
        assert not panel.cut_bar.isVisibleTo(panel)

        window._toggle_player_fullscreen()
        assert window._fs_window is None
        assert dock.widget() is panel  # Panel ist zurück im Dock
        assert not dock.isHidden()
        assert panel.transport.isVisibleTo(panel)  # Bedienelemente wieder da
        assert window.focusWidget() is window.player  # Tastatur wieder beim Player

    def test_player_maximized_keeps_controls(self, window, qtbot):
        panel = window.player_panel
        window._toggle_player_maximized()
        fs = window._fs_window
        assert fs is not None
        assert panel.transport.isVisibleTo(panel)  # Maximiert behält die Bedienung
        assert panel.cut_bar.isVisibleTo(panel)
        # Geometrie wird verzögert angewandt (xfwm-Normalgrößen-Restore)
        qtbot.waitUntil(lambda: fs.geometry() == fs.screen().geometry(), timeout=1000)
        window._toggle_player_maximized()
        assert window._fs_window is None

    def test_delayed_geometry_skips_closed_window(self, window, qtbot):
        window._toggle_player_maximized()
        window._toggle_player_maximized()  # sofort wieder schließen
        qtbot.wait(120)  # verzögertes apply_geometry feuert ins Leere (kein Crash)
        assert window._fs_window is None

    def test_switch_between_maximized_and_fullscreen(self, window):
        panel = window.player_panel
        window._toggle_player_maximized()
        fs = window._fs_window
        window._toggle_player_fullscreen()  # Wechsel ohne neues Fenster
        assert window._fs_window is fs
        assert not panel.transport.isVisibleTo(panel)
        window.player_panel.fullscreen_exit_requested.emit()  # Esc beendet beides
        assert window._fs_window is None
        assert panel.transport.isVisibleTo(panel)

    def test_float_button_tooltip_follows_state(self, window):
        from PySide6.QtWidgets import QAbstractButton

        btn = window.player_dock.findChild(QAbstractButton, 'qt_dockwidget_floatbutton')
        assert btn is not None
        window.player_dock.topLevelChanged.emit(True)
        assert btn.toolTip() == 'Playerfenster andocken'
        window.player_dock.topLevelChanged.emit(False)
        assert btn.toolTip() == 'Playerfenster lösen'

    def test_fullscreen_signals_wired_and_idempotent(self, window):
        window._set_player_view(None)  # bereits aus -> no-op
        window.player_panel.fullscreen_toggled.emit()
        assert window._player_view == 'vollbild'
        window.player_panel.fullscreen_exit_requested.emit()
        assert window._player_view is None
        window.player_panel.maximize_toggled.emit()
        assert window._player_view == 'maximiert'
        window.player_panel.maximize_toggled.emit()
        assert window._player_view is None

    def test_close_event_shuts_down(self, window, fake_mpv):
        window.close()
        assert fake_mpv.instances[0].terminated

    def test_ctrl_q_closes_window(self, window, fake_mpv):
        from PySide6.QtGui import QShortcut

        quit_sc = next(
            sc for sc in window.findChildren(QShortcut) if sc.key().toString() == 'Ctrl+Q'
        )
        quit_sc.activated.emit()
        assert fake_mpv.instances[0].terminated  # closeEvent lief (sauberer Shutdown)
