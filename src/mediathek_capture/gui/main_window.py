"""Hauptfenster: Senderliste | Tabs (EPG, Suche, Aufnahmen, Timer)
über dem Player-Dock (inkl. Schnitt); Statusbar mit Online-/NTP-Anzeige."""

from __future__ import annotations

import logging
from typing import Literal

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QDockWidget,
    QLabel,
    QMainWindow,
    QProgressBar,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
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


def _tooltip_float_button(widget: QWidget, floating: bool = False) -> None:
    """Setzt den zustandsabhängigen Tooltip auf Qts Dock-Float-Knopf.

    Der interne Objektname ist seit Qt 4 stabil; fehlt der Knopf in einem
    Style, bleibt der Aufruf folgenlos.
    """
    btn = widget.findChild(QAbstractButton, 'qt_dockwidget_floatbutton')
    if btn is not None:
        btn.setToolTip('Playerfenster andocken' if floating else 'Playerfenster lösen')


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
        dock.topLevelChanged.connect(self._on_dock_floating_changed)
        self._player_view: Literal['maximiert', 'vollbild'] | None = None
        self._fs_window: QWidget | None = None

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
        for index, tip in enumerate(
            (
                'Tagesprogramm des gewählten Senders (aufnehmen/Timer anlegen)',
                'Programm aller Sender und Mediatheken durchsuchen',
                'Aufnahmen abspielen, erweitern, schneiden, exportieren, löschen',
                'Geplante Aufnahmen verwalten',
            )
        ):
            self.tabs.setTabToolTip(index, tip)

        splitter = QSplitter()
        splitter.addWidget(self.channels_view)
        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([300, 1100])
        self.setCentralWidget(splitter)

        # Statusbar: links laufende Aktivität + Download-Fortschritt,
        # rechts A/V-Info + Systemstatus
        self.activity_label = QLabel('')
        self.statusBar().addWidget(self.activity_label, 1)
        self.download_bar = QProgressBar()
        self.download_bar.setRange(0, 100)
        self.download_bar.setFixedWidth(160)
        self.download_bar.setToolTip('Fortschritt des Mediathek-Downloads')
        self.download_bar.hide()
        self.statusBar().addWidget(self.download_bar)
        self.av_label = QLabel('')
        self.av_label.setStyleSheet('color: #909090;')
        self.online_label = QLabel('● online')
        self.online_label.setStyleSheet('color: #4caf50;')
        self.ntp_label = QLabel('NTP: prüfe ...')
        self.power_label = QLabel(services.power.summary())
        self.power_label.setToolTip(
            'Suspend wird blockiert, solange Timer anstehen oder aufgenommen wird.\n'
            'Achtung: Bis systemd 256 kann Suspend vom selben Benutzer (D-Bus)\n'
            'Block-Inhibitoren umgehen; auf XFCE hilft die Session-PM-Kompatibilität.'
        )
        self.statusBar().addPermanentWidget(self.av_label)
        self.statusBar().addPermanentWidget(self.power_label)
        self.statusBar().addPermanentWidget(self.ntp_label)
        self.statusBar().addPermanentWidget(self.online_label)

        # Verdrahtung
        self.channels_view.preview_requested.connect(self._toggle_live)
        self.channels_view.channel_selected.connect(self.epg_view.set_channel)
        self.channels_view.filter_edit.escape_pressed.connect(self.player.setFocus)
        self.player_panel.live_state_changed.connect(self.channels_view.set_live_running)
        self.player_panel.recording_started.connect(self._on_recording_started)
        self.player_panel.status_message.connect(self.activity_label.setText)
        self.player_panel.av_info_changed.connect(self.av_label.setText)
        self.epg_view.timer_created.connect(self.timers_view.refresh)
        self.search_view.timer_created.connect(self.timers_view.refresh)
        self.search_view.activity.connect(self.activity_label.setText)
        self.search_view.download_progress.connect(self._on_download_progress)
        self.recordings_view.play_requested.connect(self._play_file)
        self.recordings_view.cut_requested.connect(self._open_cut)
        self.player_panel.fullscreen_toggled.connect(self._toggle_player_fullscreen)
        self.player_panel.maximize_toggled.connect(self._toggle_player_maximized)
        self.player_panel.fullscreen_exit_requested.connect(lambda: self._set_player_view(None))
        self.services.connectivity_changed.connect(self._on_connectivity)
        self.services.timer_event.connect(self._on_timer_event)
        self.services.power_status_changed.connect(self.power_label.setText)

        # Strg+F fokussiert das Senderfilter-Feld (Esc gibt den Fokus zurück)
        focus_filter = QShortcut(QKeySequence('Ctrl+F'), self)
        focus_filter.setContext(Qt.ShortcutContext.ApplicationShortcut)
        focus_filter.activated.connect(self._focus_channel_filter)
        # Strg+Q beendet die Anwendung (löst den normalen closeEvent aus)
        quit_shortcut = QShortcut(QKeySequence('Ctrl+Q'), self)
        quit_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        quit_shortcut.activated.connect(self.close)
        # Tastatur landet standardmäßig beim Player
        QTimer.singleShot(0, self.player.setFocus)

        # Erst starten, wenn der qasync-Loop läuft
        QTimer.singleShot(0, lambda: run_bg(self._check_ntp()))

    def _on_download_progress(self, percent: int) -> None:
        """Download-Fortschritt aus der Suche in der Statusleiste spiegeln."""
        if percent == SearchView.PROGRESS_DONE:
            self.download_bar.hide()
            self.download_bar.setRange(0, 100)
            return
        self.download_bar.show()
        if percent == SearchView.PROGRESS_BUSY:
            self.download_bar.setRange(0, 0)  # Dauer unbekannt: Laufbalken
        else:
            self.download_bar.setRange(0, 100)
            self.download_bar.setValue(percent)

    def _focus_channel_filter(self) -> None:
        self.channels_view.filter_edit.setFocus()
        self.channels_view.filter_edit.selectAll()

    # --- Aktionen ---

    def _toggle_live(self, channel: Channel) -> None:
        if not self.player.available:
            self.statusBar().showMessage('libmpv fehlt, Vorschau nicht möglich', 5000)
            return
        if self.player_panel.is_live_like:
            self.player_panel.stop_live()
            return
        self.statusBar().showMessage(f'Livestream: {channel.name}', 3000)
        self.player_panel.play_live(channel)

    def _on_recording_started(self, _session_id: str) -> None:
        self.recordings_view.refresh()
        self.tabs.setCurrentWidget(self.recordings_view)

    def _play_file(self, path: str) -> None:
        if not self.player.available:
            self.statusBar().showMessage('libmpv fehlt, Wiedergabe nicht möglich', 5000)
            return
        self.player_panel.play_file(path)

    def _open_cut(self, session_id: str) -> None:
        self.player_dock.raise_()
        self.player_panel.load_session(session_id)

    # --- Maximieren / Vollbild ---

    def _on_dock_floating_changed(self, floating: bool) -> None:
        _tooltip_float_button(self.player_dock, floating)

    def _toggle_player_fullscreen(self) -> None:
        """Vollbild: nur das Bild, keine Bedienelemente (F/Doppelklick/Esc)."""
        self._set_player_view(None if self._player_view == 'vollbild' else 'vollbild')

    def _toggle_player_maximized(self) -> None:
        """Maximiert: bildschirmfüllendes Fenster mit Bedienelementen."""
        self._set_player_view(None if self._player_view == 'maximiert' else 'maximiert')

    def _set_player_view(self, mode: Literal['maximiert', 'vollbild'] | None) -> None:
        """Player-Ansicht über ein eigenes rahmenloses Top-Level-Fenster.

        xfwm4 verweigert _NET_WM_STATE_FULLSCREEN für schwebende
        Dock-Fenster, und QDockWidget verwaltet seine Window-Flags intern
        (direkte Flag-Manipulation ist unzuverlässig). Deshalb wandert das
        PlayerPanel in ein eigenes Fenster und danach zurück ins Dock; Qt
        erhält dabei das native mpv-Fenster (wie beim Floating des Docks).

        'maximiert' = rahmenlos in Bildschirmgröße, Bedienelemente bleiben;
        das Desktop-Panel (Taskleiste) bleibt darüber sichtbar.
        'vollbild' = echtes WM-Vollbild (showFullScreen) über allem, ohne
        Bedienelemente, wie bei mpv.
        """
        if mode == self._player_view:
            return
        prev, self._player_view = self._player_view, mode
        dock = self.player_dock
        self.player_panel.set_video_only(mode == 'vollbild')
        if mode is None:
            dock.setWidget(self.player_panel)
            dock.show()
            assert self._fs_window is not None  # Invariante: beim Eintritt gesetzt
            self._fs_window.close()
            self._fs_window = None
            # das Schließen des Vollbildfensters lässt den Fokus verwaisen
            self.activateWindow()
            self.player.setFocus()
            return
        if prev is None:
            fs = QWidget(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
            fs.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            layout = QVBoxLayout(fs)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.player_panel)
            self._fs_window = fs
            dock.hide()
        fs = self._fs_window
        assert fs is not None
        if mode == 'vollbild':
            fs.showFullScreen()
        else:
            fs.showNormal()
            fs.show()

            def apply_geometry(fs: QWidget = fs) -> None:
                # nur wenn das Fenster noch die aktive Ansicht ist
                # (WA_DeleteOnClose: nach dem Schließen wäre fs zerstört)
                if self._fs_window is fs:
                    fs.setGeometry(fs.screen().geometry())

            # Geometrie erst nach dem Zustandswechsel anwenden: xfwm stellt
            # beim Verlassen des Vollbilds asynchron die gemerkte
            # Normalgröße wieder her und würde ein sofortiges setGeometry
            # überschreiben
            QTimer.singleShot(50, apply_geometry)
        fs.raise_()
        self.player.setFocus()  # Tastenkürzel (Esc/F) sofort nutzbar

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
