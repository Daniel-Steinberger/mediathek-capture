"""Zentrales Player-Panel: Videofläche, Transportleiste und Schnittleiste.

Die zentrale Oberfläche für Aufnahme-Wiedergabe und Schnitt; Livestream und
Timeshift folgen etappenweise (siehe
plans/2026-07-04-player-livestream-timeshift.md).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLineEdit, QVBoxLayout, QWidget

from ...ffmpeg.concat import build_preview
from ...ffmpeg.cut import keyframe_cut, smart_cut
from ...ffmpeg.runner import FfmpegError, keyframe_times
from ...hls.playlist import load_master
from ...models import Channel, EpgEntry
from ...preview.coverage import session_coverage
from ...preview.timeshift import (
    TimeshiftSource,
    build_timeshift,
    epg_blocks,
    refresh_timeshift,
    write_timeshift_window,
)
from ..services import AppServices, run_bg
from .controls import TimelineWidget, TransportBar, ZoomFunnelWidget, fmt_time
from .cut_bar import CutBar
from .marks import MarksController
from .modes import PlayerMode
from .mpv_widget import MpvWidget
from .timemap import FixedStartMapper, NoMapper, TimeshiftMapper

log = logging.getLogger(__name__)

TIMESHIFT_REFRESH_MS = 15_000
LIVE_EDGE_BACKOFF_S = 10.0  # Einstieg kurz vor der Live-Kante


class PlayerPanel(QWidget):
    """Bündelt MpvWidget, TransportBar und CutBar zum zentralen Player."""

    fullscreen_toggled = Signal()
    maximize_toggled = Signal()
    fullscreen_exit_requested = Signal()
    live_state_changed = Signal(bool)
    recording_started = Signal(str)  # session_id
    status_message = Signal(str)  # Aktivität/Meldungen für die Statusleiste
    av_info_changed = Signal(str)  # z.B. '1280x720, aac 48 kHz stereo'

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.player = MpvWidget()
        self.transport = TransportBar(self.player)
        self.cut_bar = CutBar()
        self.marks = MarksController(self)
        self.mode = PlayerMode.IDLE
        self.session_id: str | None = None
        self.preview_path: Path | None = None
        self._live_channel: Channel | None = None
        self._timeshift: TimeshiftSource | None = None
        self._timeshift_playing = False  # False: Live-URL läuft, Playlist nur bei Bedarf
        self._loading = False  # Quellwechsel läuft (Status wird beim ersten Frame geleert)
        self._epg_entries: list[EpgEntry] = []
        self._video_info = ''
        self._audio_info = ''
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(TIMESHIFT_REFRESH_MS)
        self._refresh_timer.timeout.connect(lambda: run_bg(self._refresh_timeshift(), self._status))

        # Zoom-Ausschnitt: zweite Zeitleiste + Trichter zur Hauptleiste
        self.zoom_timeline = TimelineWidget()
        self.zoom_funnel = ZoomFunnelWidget()
        self.zoom_timeline.hide()
        self.zoom_funnel.hide()
        self.transport.timelines.append(self.zoom_timeline)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self._layout = layout
        layout.addWidget(self.player, 1)
        layout.addWidget(self.zoom_timeline)
        layout.addWidget(self.zoom_funnel)
        layout.addWidget(self.transport)
        layout.addWidget(self.cut_bar)

        self.cut_bar.in_btn.clicked.connect(self.set_in)
        self.cut_bar.out_btn.clicked.connect(self.set_out)
        self.cut_bar.goto_in_btn.clicked.connect(lambda: self._goto(self.marks.mark_in))
        self.cut_bar.goto_out_btn.clicked.connect(lambda: self._goto(self.marks.mark_out))
        self.cut_bar.export_btn.clicked.connect(self._export)
        self.cut_bar.record_btn.clicked.connect(self._record_live)
        self.cut_bar.audio_box.currentIndexChanged.connect(self._on_audio_selected)
        self.cut_bar.cache_check.setChecked(services.cfg.timeshift_cache)
        self.cut_bar.cache_check.toggled.connect(services.set_timeshift_cache)
        self.cut_bar.zoom_check.toggled.connect(self._set_zoom_enabled)
        self.cut_bar.zoom_check.setChecked(services.cfg.timeshift_zoom)
        self.zoom_timeline.seek_requested.connect(lambda t: self.transport.seek_handler(t))
        self.zoom_funnel.range_changed.connect(self.zoom_timeline.set_view)
        self.transport.duration_updated.connect(self.zoom_funnel.set_duration)
        for timeline in (self.transport.timeline, self.zoom_timeline):
            timeline.zoom_align_start.connect(self._zoom_align_start)
            timeline.zoom_align_end.connect(self._zoom_align_end)
        self.cut_bar.programme_end_btn.clicked.connect(self._until_programme_end)
        self.cut_bar.live_edge_btn.clicked.connect(self._goto_live_edge)
        self.transport.relative_seek_handler = self._seek_relative
        self.transport.fullscreen_toggled.connect(self.fullscreen_toggled)
        self.transport.maximize_toggled.connect(self.maximize_toggled)
        self.player.double_clicked.connect(self.fullscreen_toggled)
        self.player.clicked.connect(self.player.setFocus, Qt.ConnectionType.QueuedConnection)
        self.player.position_changed.connect(
            self._on_player_position, Qt.ConnectionType.QueuedConnection
        )
        self.player.video_info_changed.connect(
            self._on_video_info, Qt.ConnectionType.QueuedConnection
        )
        self.player.audio_info_changed.connect(
            self._on_audio_info, Qt.ConnectionType.QueuedConnection
        )

        # Tastenkürzel an mpv orientiert; feuern nur bei Fokus im Panel
        for key, fn in (
            ('I', self.set_in),
            ('O', self.set_out),
            (',', lambda: self.player.frame_step(backwards=True)),
            ('.', lambda: self.player.frame_step()),
            ('Space', self.player.toggle_pause),
            ('Left', lambda: self._seek_relative(-5)),
            ('Right', lambda: self._seek_relative(5)),
            ('Up', lambda: self._seek_relative(60)),
            ('Down', lambda: self._seek_relative(-60)),
            ('M', self.player.toggle_mute),
            ('9', lambda: self.player.add_volume(-2)),
            ('0', lambda: self.player.add_volume(2)),
            ('F', self.fullscreen_toggled.emit),
            ('Escape', self.fullscreen_exit_requested.emit),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(self._guarded(fn))

    def set_video_only(self, on: bool) -> None:
        """Vollbild: nur das Bild zeigen, alle Bedienelemente ausblenden.

        Auch die Layout-Ränder verschwinden, damit das Video randlos bis
        zum Bildschirmrand reicht.
        """
        for w in (self.transport, self.cut_bar):
            w.setVisible(not on)
        zoom_on = not on and self.cut_bar.zoom_check.isChecked()
        self.zoom_timeline.setVisible(zoom_on)
        self.zoom_funnel.setVisible(zoom_on)
        margin = 0 if on else 4
        self._layout.setContentsMargins(margin, margin, margin, margin)

    def _all_timelines(self) -> list[TimelineWidget]:
        return [self.transport.timeline, self.zoom_timeline]

    def _zoom_align_start(self, t: float) -> None:
        """Pfeil-Klick im EPG-Streifen: Zoom-Anfang auf den Sendungsanfang."""
        if self.cut_bar.zoom_check.isChecked():
            self.zoom_funnel.align_start(t)

    def _zoom_align_end(self, t: float) -> None:
        """Pfeil-Klick: Zoom-Ende auf das Sendungsende (ggf. Zukunftsbereich)."""
        if self.cut_bar.zoom_check.isChecked():
            self.zoom_funnel.align_end(t)

    def _set_zoom_enabled(self, on: bool) -> None:
        self.zoom_timeline.setVisible(on)
        self.zoom_funnel.setVisible(on)
        self.services.set_timeshift_zoom(on)
        if on:
            self.zoom_funnel.set_duration(self.transport.timeline.duration)
            self.zoom_funnel.reset_default()

    def _guarded(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Shortcut-Wrapper: nicht feuern, wenn ein Textfeld im Panel tippt."""

        def run() -> None:
            if isinstance(self.focusWidget(), QLineEdit):
                return
            fn()

        return run

    # --- Status (wird in der Statusleiste des Hauptfensters angezeigt) ---

    def _status(self, text: str) -> None:
        self.status_message.emit(text)

    def _status_loading(self, text: str) -> None:
        """Meldung für einen laufenden Quellwechsel; verschwindet beim ersten Frame."""
        self._loading = True
        self.status_message.emit(text)

    def _on_player_position(self, _pos: float) -> None:
        if self._loading:
            self._loading = False
            self.status_message.emit('')

    def _on_video_info(self, text: str) -> None:
        self._video_info = text
        self._update_status_line()

    def _on_audio_info(self, text: str) -> None:
        self._audio_info = text
        self._update_status_line()

    def _update_status_line(self) -> None:
        parts = [p for p in (self._video_info, self._audio_info) if p]
        self.av_info_changed.emit(', '.join(parts))

    # --- Marken-Delegation (Logik im MarksController) ---

    @property
    def mark_in(self) -> float | None:
        return self.marks.mark_in

    @mark_in.setter
    def mark_in(self, value: float | None) -> None:
        self.marks.mark_in = value

    @property
    def mark_out(self) -> float | None:
        return self.marks.mark_out

    @mark_out.setter
    def mark_out(self, value: float | None) -> None:
        self.marks.mark_out = value

    @property
    def keyframes(self) -> list[float]:
        return self.marks.keyframes

    @keyframes.setter
    def keyframes(self, times: list[float]) -> None:
        self.marks.set_keyframes(times)

    # --- Modus ---

    @property
    def is_live_like(self) -> bool:
        return self.mode in (PlayerMode.LIVE, PlayerMode.TIMESHIFT)

    def _set_mode(self, mode: PlayerMode) -> None:
        was_live = self.is_live_like
        self.mode = mode
        self.cut_bar.set_mode(mode)
        if was_live != self.is_live_like:
            self.live_state_changed.emit(self.is_live_like)

    def _reset_playback_context(self) -> None:
        self.session_id = None
        self.preview_path = None
        self._live_channel = None
        self._timeshift = None
        self._timeshift_playing = False
        self._epg_entries = []
        self._refresh_timer.stop()
        self.marks.clear()
        self.marks.set_keyframes([])
        self.transport.min_duration = 0.0
        self.transport.position_offset = 0.0
        self.transport.seek_handler = self.player.seek
        for timeline in self._all_timelines():
            timeline.set_keyframes([])
            timeline.set_mapper(NoMapper())
            timeline.set_downloaded_ranges([])
            timeline.set_epg_blocks([])
        self._update_labels()

    # --- Wiedergabe ---

    def play_file(self, path: str) -> None:
        """Einfache Datei-Wiedergabe ohne Schnitt-Kontext."""
        self._reset_playback_context()
        self._set_mode(PlayerMode.FILE)
        self.player.play(path)
        self.player.setFocus()

    def play_live(self, channel: Channel) -> None:
        """Livestream sofort abspielen; Timeshift wird im Hintergrund gebaut."""
        self._reset_playback_context()
        self._live_channel = channel
        self.cut_bar.info.setText(f'<b>{channel.name}</b>, Livestream')
        self._status('')
        self._set_mode(PlayerMode.LIVE)
        self.player.play(channel.master_url)
        self.player.setFocus()
        run_bg(self._load_audio_options(channel), self._status)
        run_bg(self._start_timeshift(channel), self._timeshift_failed)

    def stop_live(self) -> None:
        self.player.stop()
        self._reset_playback_context()
        self.cut_bar.info.setText("Keine Aufnahme geladen, in 'Aufnahmen' auf ✂ Schneiden klicken.")
        self._set_mode(PlayerMode.IDLE)

    async def _load_audio_options(self, channel: Channel) -> None:
        master = await load_master(self.services.client, self.services.monitor, channel.master_url)
        self.cut_bar.set_audio_options(master.audios)

    def _on_audio_selected(self, _index: int) -> None:
        self.player.set_audio_language(self.cut_bar.audio_box.currentData())

    # --- Timeshift ---

    async def _start_timeshift(self, channel: Channel) -> None:
        source = await build_timeshift(
            self.services.client,
            self.services.monitor,
            self.services.cfg,
            channel,
            self.services.timeshift_dir(channel.id),
            on_progress=lambda msg: self._status(f'Timeshift: {msg}'),
        )
        current = self._live_channel
        if current is None or current.id != channel.id:
            return  # inzwischen gestoppt oder anderer Sender
        # Der Livestream läuft ungestört weiter; erst ein Seek in die
        # Vergangenheit wechselt auf die Timeshift-Playlist (mpv braucht
        # zum Öffnen der riesigen Playlist mehrere Sekunden).
        self._timeshift = source
        self._timeshift_playing = False
        self._set_mode(PlayerMode.TIMESHIFT)
        self._apply_timeshift_timeline()
        self._anchor_live_position()
        self.transport.seek_handler = self._seek_timeshift
        self._refresh_timer.start()
        self._status('Timeshift bereit, lade EPG ...')
        await self._load_epg(source)
        self._status(
            f'Timeshift bereit: {source.lookback_s / 3600:.1f} h Rückschau, '
            'zum Zurückspulen in die Zeitleiste klicken'
        )

    def _timeshift_failed(self, msg: str) -> None:
        self._status(f'Timeshift nicht verfügbar ({msg}), Live-Wiedergabe ohne Rückspulen.')

    def _anchor_live_position(self) -> None:
        """Anzeige-Versatz: mpv-Position der Live-URL auf die Timeline mappen.

        Beide Uhren laufen synchron (1 s/s), der Versatz ist also konstant
        und wird beim Refresh nachjustiert.
        """
        source = self._timeshift
        assert source is not None
        now = datetime.now().astimezone()
        self.transport.position_offset = source.pos_for(now) - self.player.position_s

    def _seek_relative(self, delta_s: float) -> None:
        """Relativer Seek; wechselt im Timeshift bei Bedarf auf die Playlist.

        Auf der Live-URL kann mpv nur innerhalb des eigenen Puffers zurück;
        Ziele davor (vor dem Start des Livestreams) gehen über die
        Timeshift-Playlist.
        """
        source = self._timeshift
        if source is None or self.mode is not PlayerMode.TIMESHIFT:
            self.player.seek_relative(delta_s)
            return
        if self._timeshift_playing:
            self._seek_timeshift(max(0.0, self._current_pos() + delta_s))
            return
        if delta_s >= 0 or self.player.position_s + delta_s >= 0:
            self.player.seek_relative(delta_s)  # bleibt im mpv-Puffer
            return
        self._seek_timeshift(max(0.0, self._current_pos() + delta_s))

    def _seek_timeshift(self, t: float) -> None:
        """Timeline-Seek im Timeshift: bei Bedarf die Wiedergabequelle wechseln."""
        source = self._timeshift
        assert source is not None  # Handler ist nur im Timeshift-Modus gesetzt
        near_live = t >= source.duration_s - 3 * LIVE_EDGE_BACKOFF_S
        if self._timeshift_playing:
            if near_live:
                self._goto_live_edge()  # zurück zum echten Livestream
            elif t < self.transport.position_offset:
                self._open_timeshift_at(t)  # vor dem aktuellen Fenster: neu fenstern
            else:
                self.player.seek(t - self.transport.position_offset)
        elif not near_live:
            self._open_timeshift_at(t)
        # near_live ohne Timeshift-Wiedergabe: es läuft bereits live, nichts zu tun

    def _open_timeshift_at(self, t: float) -> None:
        """Timeshift-Playlist als Fenster ab der Zielposition öffnen."""
        source = self._timeshift
        assert source is not None
        self._timeshift_playing = True
        path, window_start = write_timeshift_window(source, t)
        self.transport.position_offset = window_start
        self._status_loading(f'Öffne Timeshift bei {source.time_at(t):%H:%M:%S} ...')
        self.player.play(str(path), start_s=t - window_start)

    def _apply_timeshift_timeline(self) -> None:
        source = self._timeshift
        assert source is not None
        self.transport.min_duration = source.duration_s
        coverage = session_coverage(self.services.store, source.channel.id)
        coverage += self.services.timeshift_cache.coverage(source.channel.id)
        ranges = [(source.pos_for(r.start), source.pos_for(r.end)) for r in coverage]
        for timeline in self._all_timelines():
            timeline.set_mapper(TimeshiftMapper(source))
            timeline.set_duration(max(timeline.duration, source.duration_s))
            timeline.set_downloaded_ranges([r for r in ranges if r[1] > r[0]])
            timeline.set_epg_blocks(epg_blocks(self._epg_entries, source))
        self.zoom_funnel.set_duration(self.transport.timeline.duration)

    async def _load_epg(self, source: TimeshiftSource) -> None:
        """EPG-Einträge für das Timeshift-Fenster laden (Fehler tolerieren)."""
        entries: list[EpgEntry] = []
        day = source.start_time.astimezone().date()
        last = source.end_time.astimezone().date()
        try:
            while day <= last:
                entries += await self.services.epg_cache.get_day(
                    self.services.client, self.services.monitor, source.channel, day
                )
                day += timedelta(days=1)
        except Exception:  # EPG ist optional, Timeshift funktioniert auch ohne
            log.exception('EPG für Timeshift nicht ladbar')
            return
        self._epg_entries = entries
        self._apply_timeshift_timeline()

    async def _refresh_timeshift(self) -> None:
        source = self._timeshift
        if source is None:
            return
        self._timeshift = await refresh_timeshift(
            self.services.client, self.services.monitor, self.services.cfg, source
        )
        if self.services.cfg.timeshift_cache:
            try:
                await self.services.timeshift_cache.prefetch(
                    self._timeshift,
                    self.services.client,
                    self.services.monitor,
                    self.services.cfg,
                    self._current_pos(),
                )
            except Exception:  # Cache ist optional, Wiedergabe läuft weiter
                log.exception('Timeshift-Cache: Prefetch fehlgeschlagen')
        self._apply_timeshift_timeline()
        if not self._timeshift_playing:
            self._anchor_live_position()

    def _goto_live_edge(self) -> None:
        """Zurück an die Live-Kante: wieder den echten Livestream abspielen."""
        channel = self._live_channel
        if channel is None or self._timeshift is None:
            return
        self._timeshift_playing = False
        self._status_loading('Wechsle zur Live-Kante ...')
        self.player.play(channel.master_url)
        self._anchor_live_position()

    def _until_programme_end(self) -> None:
        now = datetime.now().astimezone()
        entry = next((e for e in self._epg_entries if e.start <= now < e.end), None)
        if entry is None:
            self._status('Keine EPG-Daten zur laufenden Sendung.')
            return
        self.cut_bar.set_until(entry.end.astimezone())

    def load_session(self, session_id: str) -> None:
        self._reset_playback_context()
        self.session_id = session_id
        self._set_mode(PlayerMode.SESSION)
        session = self.services.store.load(session_id)
        self.cut_bar.info.setText(f'<b>{session.title}</b>, baue Vorschau ...')
        self._status(f'Baue Vorschau für {session.title} ...')
        self.player.setFocus()
        run_bg(self._prepare(session_id), self._status)

    async def _prepare(self, session_id: str) -> None:
        session = self.services.store.load(session_id)
        self.preview_path = await build_preview(session, self.services.store)
        self.keyframes = await keyframe_times(str(self.preview_path))
        for timeline in self._all_timelines():
            timeline.set_keyframes(self.keyframes)
        self._install_session_mapper(session_id)
        self.cut_bar.info.setText(
            f'<b>{session.title}</b>, {self.preview_path.name}, '
            f'{len(self.keyframes)} Keyframes. Mit I/O In- und Out-Punkt setzen, '
            f"',' / '.' für Frame-Schritte."
        )
        self._status('')
        self.player.play(str(self.preview_path))

    def _install_session_mapper(self, session_id: str) -> None:
        """Wanduhr-Zuordnung der Aufnahme aus dem ersten Segment ableiten."""
        session = self.services.store.load(session_id)
        for kind, _track in session.tracks:
            segs = self.services.store.load_segments(session_id, kind)
            done = [segs[n] for n in sorted(segs) if segs[n].state == 'done']
            if done and done[0].wall_time is not None:
                for timeline in self._all_timelines():
                    timeline.set_mapper(FixedStartMapper(done[0].wall_time))
                return
        for timeline in self._all_timelines():
            timeline.set_mapper(NoMapper())

    # --- Marker ---

    def _current_pos(self) -> float:
        """Aktuelle Position in Timeline-Koordinaten (inkl. Live-Versatz)."""
        return self.player.position_s + self.transport.position_offset

    def set_in(self) -> None:
        self.marks.set_in(self._current_pos())
        self._update_labels()

    def set_out(self) -> None:
        self.marks.set_out(self._current_pos())
        self._update_labels()

    def _goto(self, t: float | None) -> None:
        if t is not None:
            self.transport.seek_handler(t)

    def _update_labels(self) -> None:
        self.cut_bar.in_label.setText(
            f'In: {fmt_time(self.mark_in)}' if self.mark_in is not None else 'In: -'
        )
        self.cut_bar.out_label.setText(
            f'Out: {fmt_time(self.mark_out)}' if self.mark_out is not None else 'Out: -'
        )
        for timeline in self._all_timelines():
            timeline.set_marks(self.mark_in, self.mark_out)
        self.cut_bar.snap_label.setText(self.marks.snap_text())

    # --- Aufnahme aus dem Player (Livestream) ---

    def _recording_start_time(self) -> datetime:
        """In-Marke als Aufnahmestart; ohne Marke oder Zeit-Mapper zählt 'jetzt'."""
        if self.mark_in is not None:
            wall = self.transport.timeline.mapper.wall_time_for(self.mark_in)
            if wall is not None:
                return wall
        return datetime.now().astimezone()

    def _record_live(self) -> None:
        channel = self._live_channel
        if channel is None:
            self._status('Kein Livestream aktiv.')
            return
        start = self._recording_start_time()
        end = self.cut_bar.until_datetime()
        if end is not None and end <= start:
            self._status('Endzeit muss nach dem Startpunkt liegen.')
            return
        quality = self.cut_bar.quality_box.currentText()
        audio_language = self.cut_bar.audio_box.currentData()
        self._status(f'Starte Aufnahme: {channel.name} ({quality})')
        run_bg(
            self._start_recording(channel, start, end, quality, audio_language),
            self._status,
        )

    async def _start_recording(
        self,
        channel: Channel,
        start: datetime,
        end: datetime | None,
        quality: str,
        audio_language: str | None,
    ) -> None:
        session = await self.services.start_past_recording(
            channel, start=start, end=end, quality=quality, audio_language=audio_language
        )
        self._status(f'Aufnahme läuft: {session.id}')
        self.recording_started.emit(session.id)

    # --- Export ---

    def _export(self) -> None:
        if not (self.session_id and self.preview_path and self.preview_path.exists()):
            self._status('Keine Vorschau geladen.')
            return
        if self.mark_in is None or self.mark_out is None:
            self._status('Bitte In- und Out-Punkt setzen (I/O).')
            return
        session = self.services.store.load(self.session_id)
        name = self.cut_bar.name_edit.text().strip() or f'{session.title.replace(" ", "_")}_schnitt'
        out = self.services.store.path(self.session_id) / 'export' / f'{name}.mkv'
        smart = self.cut_bar.smart_check.isChecked()
        self._status(('Smart-Cut' if smart else 'Keyframe-Cut') + ' läuft ...')
        run_bg(self._do_cut(out, smart), self._status)

    async def _do_cut(self, out: Path, smart: bool) -> None:
        assert self.preview_path and self.mark_in is not None and self.mark_out is not None
        progress = lambda p: self._status(f'Schneide: {p * 100:.0f} %')  # noqa: E731
        try:
            if smart:
                await smart_cut(self.preview_path, out, self.mark_in, self.mark_out, progress)
            else:
                await keyframe_cut(self.preview_path, out, self.mark_in, self.mark_out, progress)
        except FfmpegError as e:
            self._status(f'Schnitt fehlgeschlagen: {e}')
            return
        self._status(f'Fertig: {out}')
