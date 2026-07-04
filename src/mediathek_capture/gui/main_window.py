"""Hauptfenster: Senderliste | Tabs (EPG, Suche, Aufnahmen, Timer)
über dem Player-Dock (inkl. Schnitt); Statusbar mit Online-/NTP-Anzeige."""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QDockWidget,
    QLabel,
    QMainWindow,
    QSplitter,
    QTabWidget,
    QWidget,
)

from ..models import Channel
from .player.panel import PlayerPanel
from .services import AppServices, run_bg
from .views.channels_view import ChannelsView
from .views.epg_view import EpgView
from .views.recordings_view import RecordingsView
from .views.search_view import SearchView
from .views.timers_view import TimersView

log = logging.getLogger(__name__)


def _tooltip_float_button(widget: QWidget) -> None:
    """Setzt einen Tooltip auf Qts eingebauten Dock-Float-Knopf.

    Der interne Objektname ist seit Qt 4 stabil; fehlt der Knopf in einem
    Style, bleibt der Aufruf folgenlos.
    """
    btn = widget.findChild(QAbstractButton, 'qt_dockwidget_floatbutton')
    if btn is not None:
        btn.setToolTip('Playerfenster lösen')


class MainWindow(QMainWindow):
    def __init__(self, services: AppServices) -> None:
        super().__init__()
        self.services = services
        self.setWindowTitle('mediathek-capture')
        self.resize(1400, 900)

        # Player-Dock (unten)
        self.player_panel = PlayerPanel(services)
        self.player = self.player_panel.player
        self.transport = self.player_panel.transport
        dock = QDockWidget('Player', self)
        dock.setWidget(self.player_panel)
        dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
        )
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
        self.player_dock = dock
        _tooltip_float_button(dock)
        self._player_fullscreen = False
        self._dock_was_floating = False

        # Views
        self.channels_view = ChannelsView()
        self.epg_view = EpgView(services)
        self.search_view = SearchView(services)
        self.recordings_view = RecordingsView(services)
        self.timers_view = TimersView(services)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.epg_view, 'Programm (EPG)')
        self.tabs.addTab(self.search_view, 'Suche')
        self.tabs.addTab(self.recordings_view, 'Aufnahmen')
        self.tabs.addTab(self.timers_view, 'Timer')

        splitter = QSplitter()
        splitter.addWidget(self.channels_view)
        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([300, 1100])
        self.setCentralWidget(splitter)

        # Statusbar
        self.online_label = QLabel('● online')
        self.online_label.setStyleSheet('color: #4caf50;')
        self.ntp_label = QLabel('NTP: prüfe ...')
        self.power_label = QLabel(services.power.summary())
        self.power_label.setToolTip(
            'Suspend wird blockiert, solange Timer anstehen oder aufgenommen wird.\n'
            'Achtung: Bis systemd 256 kann Suspend vom selben Benutzer (D-Bus)\n'
            'Block-Inhibitoren umgehen; auf XFCE hilft die Session-PM-Kompatibilität.'
        )
        self.statusBar().addPermanentWidget(self.power_label)
        self.statusBar().addPermanentWidget(self.ntp_label)
        self.statusBar().addPermanentWidget(self.online_label)

        # Verdrahtung
        self.channels_view.preview_requested.connect(self._preview_channel)
        self.channels_view.record_requested.connect(self._record_channel)
        self.channels_view.channel_selected.connect(self.epg_view.set_channel)
        self.epg_view.timer_created.connect(self.timers_view.refresh)
        self.search_view.timer_created.connect(self.timers_view.refresh)
        self.recordings_view.play_requested.connect(self._play_file)
        self.recordings_view.cut_requested.connect(self._open_cut)
        self.player_panel.fullscreen_toggled.connect(self._toggle_player_fullscreen)
        self.player_panel.fullscreen_exit_requested.connect(
            lambda: self._set_player_fullscreen(False)
        )
        self.services.connectivity_changed.connect(self._on_connectivity)
        self.services.timer_event.connect(self._on_timer_event)
        self.services.power_status_changed.connect(self.power_label.setText)

        # Erst starten, wenn der qasync-Loop läuft
        QTimer.singleShot(0, lambda: run_bg(self._check_ntp()))

    # --- Aktionen ---

    def _preview_channel(self, channel: Channel) -> None:
        if not self.player.available:
            self.statusBar().showMessage('libmpv fehlt, Vorschau nicht möglich', 5000)
            return
        self.statusBar().showMessage(f'Live-Vorschau: {channel.name}', 3000)
        self.transport.timeline.set_keyframes([])
        self.transport.timeline.set_marks(None, None)
        self.player.play(channel.master_url)

    def _record_channel(self, channel: Channel, quality: str) -> None:
        self.statusBar().showMessage(f'Starte Aufnahme: {channel.name} ({quality})', 5000)

        async def _start() -> None:
            await self.services.start_recording(channel, quality)
            self.recordings_view.refresh()
            self.tabs.setCurrentWidget(self.recordings_view)

        run_bg(_start(), lambda msg: self.statusBar().showMessage(msg, 8000))

    def _play_file(self, path: str) -> None:
        if not self.player.available:
            self.statusBar().showMessage('libmpv fehlt, Wiedergabe nicht möglich', 5000)
            return
        self.player_panel.play_file(path)

    def _open_cut(self, session_id: str) -> None:
        self.player_dock.raise_()
        self.player_panel.load_session(session_id)

    # --- Vollbild ---

    def _toggle_player_fullscreen(self) -> None:
        self._set_player_fullscreen(not self._player_fullscreen)

    def _set_player_fullscreen(self, on: bool) -> None:
        """Vollbild über das schwebende Dock, ohne das MpvWidget umzuhängen.

        Reparenting würde das wid-Embedding auf X11 gefährden; das Floating
        des Docks erhält das native Fenster (wird heute schon genutzt).
        """
        if on == self._player_fullscreen:
            return
        dock = self.player_dock
        if on:
            self._dock_was_floating = dock.isFloating()
            dock.setFloating(True)
            dock.showFullScreen()
        else:
            dock.showNormal()
            dock.setFloating(self._dock_was_floating)
        self._player_fullscreen = on

    # --- Status ---

    def _on_connectivity(self, online: bool) -> None:
        if online:
            self.online_label.setText('● online')
            self.online_label.setStyleSheet('color: #4caf50;')
        else:
            self.online_label.setText('● offline, Aufnahmen pausiert, Reconnect läuft')
            self.online_label.setStyleSheet('color: #f44336; font-weight: bold;')

    def _on_timer_event(self, job_id: str, event: str) -> None:
        texts = {
            'started': f'Timer {job_id}: Aufnahme gestartet',
            'done': f'Timer {job_id}: Aufnahme fertig',
            'failed': f'Timer {job_id}: FEHLGESCHLAGEN',
            'missed': f'Timer {job_id}: verpasst',
        }
        self.statusBar().showMessage(texts.get(event, f'Timer {job_id}: {event}'), 10000)
        self.recordings_view.refresh()

    async def _check_ntp(self) -> None:
        status = await self.services.timer_manager.ntp.check()
        if status.offset_s is None:
            self.ntp_label.setText('NTP: nicht erreichbar')
            self.ntp_label.setStyleSheet('color: #ff9800;')
        elif status.is_warning(self.services.cfg.ntp_warn_offset_s):
            self.ntp_label.setText(f'NTP: Uhr weicht {status.offset_s:+.1f} s ab!')
            self.ntp_label.setStyleSheet('color: #f44336; font-weight: bold;')
        else:
            self.ntp_label.setText(f'NTP: ok ({status.offset_s:+.2f} s)')
            self.ntp_label.setStyleSheet('')

    def closeEvent(self, event: QCloseEvent) -> None:
        self.player.close_player()
        run_bg(self.services.shutdown())
        super().closeEvent(event)
