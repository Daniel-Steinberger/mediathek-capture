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
from PySide6.QtWidgets import QLabel, QLineEdit, QVBoxLayout, QWidget

from ...ffmpeg.concat import build_preview
from ...ffmpeg.cut import keyframe_cut, smart_cut
from ...ffmpeg.runner import FfmpegError, keyframe_times
from ...hls.playlist import load_master
from ...models import Channel, EpgEntry
from ...preview.coverage import session_coverage
from ...preview.timeshift import TimeshiftSource, build_timeshift, epg_blocks, refresh_timeshift
from ..services import AppServices, run_bg
from .controls import TransportBar, fmt_time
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
        self._epg_entries: list[EpgEntry] = []
        self._video_info = ''
        self._audio_info = ''
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(TIMESHIFT_REFRESH_MS)
        self._refresh_timer.timeout.connect(
            lambda: run_bg(self._refresh_timeshift(), self.cut_bar.status.setText)
        )

        self.status_line = QLabel('')
        self.status_line.setStyleSheet('color: #909090;')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self._layout = layout
        layout.addWidget(self.player, 1)
        layout.addWidget(self.transport)
        layout.addWidget(self.cut_bar)
        layout.addWidget(self.status_line)

        self.cut_bar.in_btn.clicked.connect(self.set_in)
        self.cut_bar.out_btn.clicked.connect(self.set_out)
        self.cut_bar.goto_in_btn.clicked.connect(lambda: self._goto(self.marks.mark_in))
        self.cut_bar.goto_out_btn.clicked.connect(lambda: self._goto(self.marks.mark_out))
        self.cut_bar.export_btn.clicked.connect(self._export)
        self.cut_bar.record_btn.clicked.connect(self._record_live)
        self.cut_bar.audio_box.currentIndexChanged.connect(self._on_audio_selected)
        self.cut_bar.programme_end_btn.clicked.connect(self._until_programme_end)
        self.cut_bar.live_edge_btn.clicked.connect(self._goto_live_edge)
        self.transport.fullscreen_toggled.connect(self.fullscreen_toggled)
        self.transport.maximize_toggled.connect(self.maximize_toggled)
        self.player.double_clicked.connect(self.fullscreen_toggled)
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
            ('Left', lambda: self.player.seek_relative(-5)),
            ('Right', lambda: self.player.seek_relative(5)),
            ('Up', lambda: self.player.seek_relative(60)),
            ('Down', lambda: self.player.seek_relative(-60)),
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
        for w in (self.transport, self.cut_bar, self.status_line):
            w.setVisible(not on)
        margin = 0 if on else 4
        self._layout.setContentsMargins(margin, margin, margin, margin)

    def _guarded(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Shortcut-Wrapper: nicht feuern, wenn ein Textfeld im Panel tippt."""

        def run() -> None:
            if isinstance(self.focusWidget(), QLineEdit):
                return
            fn()

        return run

    # --- Statuszeile ---

    def _on_video_info(self, text: str) -> None:
        self._video_info = text
        self._update_status_line()

    def _on_audio_info(self, text: str) -> None:
        self._audio_info = text
        self._update_status_line()

    def _update_status_line(self) -> None:
        parts = [p for p in (self._video_info, self._audio_info) if p]
        self.status_line.setText(', '.join(parts))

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
        self._epg_entries = []
        self._refresh_timer.stop()
        self.marks.clear()
        self.marks.set_keyframes([])
        self.transport.min_duration = 0.0
        self.transport.timeline.set_keyframes([])
        self.transport.timeline.set_mapper(NoMapper())
        self.transport.timeline.set_downloaded_ranges([])
        self.transport.timeline.set_epg_blocks([])
        self._update_labels()

    # --- Wiedergabe ---

    def play_file(self, path: str) -> None:
        """Einfache Datei-Wiedergabe ohne Schnitt-Kontext."""
        self._reset_playback_context()
        self._set_mode(PlayerMode.FILE)
        self.player.play(path)

    def play_live(self, channel: Channel) -> None:
        """Livestream sofort abspielen; Timeshift wird im Hintergrund gebaut."""
        self._reset_playback_context()
        self._live_channel = channel
        self.cut_bar.info.setText(f'<b>{channel.name}</b>, Livestream')
        self.cut_bar.status.setText('')
        self._set_mode(PlayerMode.LIVE)
        self.player.play(channel.master_url)
        run_bg(self._load_audio_options(channel), self.cut_bar.status.setText)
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
            on_progress=lambda msg: self.cut_bar.status.setText(f'Timeshift: {msg}'),
        )
        current = self._live_channel
        if current is None or current.id != channel.id:
            return  # inzwischen gestoppt oder anderer Sender
        self._timeshift = source
        self._set_mode(PlayerMode.TIMESHIFT)
        self.player.play(
            str(source.playlist_path), start_s=max(0.0, source.duration_s - LIVE_EDGE_BACKOFF_S)
        )
        self._apply_timeshift_timeline()
        self._refresh_timer.start()
        self.cut_bar.status.setText(
            f'Timeshift aktiv: {source.lookback_s / 3600:.1f} h Rückschau möglich'
        )
        await self._load_epg(source)

    def _timeshift_failed(self, msg: str) -> None:
        self.cut_bar.status.setText(
            f'Timeshift nicht verfügbar ({msg}), Live-Wiedergabe ohne Rückspulen.'
        )

    def _apply_timeshift_timeline(self) -> None:
        source = self._timeshift
        assert source is not None
        timeline = self.transport.timeline
        timeline.set_mapper(TimeshiftMapper(source))
        self.transport.min_duration = source.duration_s
        timeline.set_duration(max(timeline.duration, source.duration_s))
        ranges = [
            (source.pos_for(r.start), source.pos_for(r.end))
            for r in session_coverage(self.services.store, source.channel.id)
        ]
        timeline.set_downloaded_ranges([r for r in ranges if r[1] > r[0]])
        timeline.set_epg_blocks(epg_blocks(self._epg_entries, source))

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
        self._apply_timeshift_timeline()

    def _goto_live_edge(self) -> None:
        source = self._timeshift
        if source is None:
            return
        self.player.play(
            str(source.playlist_path), start_s=max(0.0, source.duration_s - LIVE_EDGE_BACKOFF_S)
        )

    def _until_programme_end(self) -> None:
        now = datetime.now().astimezone()
        entry = next((e for e in self._epg_entries if e.start <= now < e.end), None)
        if entry is None:
            self.cut_bar.status.setText('Keine EPG-Daten zur laufenden Sendung.')
            return
        self.cut_bar.set_until(entry.end.astimezone())

    def load_session(self, session_id: str) -> None:
        self._reset_playback_context()
        self.session_id = session_id
        self._set_mode(PlayerMode.SESSION)
        session = self.services.store.load(session_id)
        self.cut_bar.info.setText(f'<b>{session.title}</b>, baue Vorschau ...')
        self.cut_bar.status.setText('')
        run_bg(self._prepare(session_id), self.cut_bar.status.setText)

    async def _prepare(self, session_id: str) -> None:
        session = self.services.store.load(session_id)
        self.preview_path = await build_preview(session, self.services.store)
        self.keyframes = await keyframe_times(str(self.preview_path))
        self.transport.timeline.set_keyframes(self.keyframes)
        self._install_session_mapper(session_id)
        self.cut_bar.info.setText(
            f'<b>{session.title}</b>, {self.preview_path.name}, '
            f'{len(self.keyframes)} Keyframes. Mit I/O In- und Out-Punkt setzen, '
            f"',' / '.' für Frame-Schritte."
        )
        self.player.play(str(self.preview_path))

    def _install_session_mapper(self, session_id: str) -> None:
        """Wanduhr-Zuordnung der Aufnahme aus dem ersten Segment ableiten."""
        session = self.services.store.load(session_id)
        for kind, _track in session.tracks:
            segs = self.services.store.load_segments(session_id, kind)
            done = [segs[n] for n in sorted(segs) if segs[n].state == 'done']
            if done and done[0].wall_time is not None:
                self.transport.timeline.set_mapper(FixedStartMapper(done[0].wall_time))
                return
        self.transport.timeline.set_mapper(NoMapper())

    # --- Marker ---

    def set_in(self) -> None:
        self.marks.set_in(self.player.position_s)
        self._update_labels()

    def set_out(self) -> None:
        self.marks.set_out(self.player.position_s)
        self._update_labels()

    def _goto(self, t: float | None) -> None:
        if t is not None:
            self.player.seek(t)

    def _update_labels(self) -> None:
        self.cut_bar.in_label.setText(
            f'In: {fmt_time(self.mark_in)}' if self.mark_in is not None else 'In: -'
        )
        self.cut_bar.out_label.setText(
            f'Out: {fmt_time(self.mark_out)}' if self.mark_out is not None else 'Out: -'
        )
        self.transport.timeline.set_marks(self.mark_in, self.mark_out)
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
            self.cut_bar.status.setText('Kein Livestream aktiv.')
            return
        start = self._recording_start_time()
        end = self.cut_bar.until_datetime()
        if end is not None and end <= start:
            self.cut_bar.status.setText('Endzeit muss nach dem Startpunkt liegen.')
            return
        quality = self.cut_bar.quality_box.currentText()
        audio_language = self.cut_bar.audio_box.currentData()
        self.cut_bar.status.setText(f'Starte Aufnahme: {channel.name} ({quality})')
        run_bg(
            self._start_recording(channel, start, end, quality, audio_language),
            self.cut_bar.status.setText,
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
        self.cut_bar.status.setText(f'Aufnahme läuft: {session.id}')
        self.recording_started.emit(session.id)

    # --- Export ---

    def _export(self) -> None:
        if not (self.session_id and self.preview_path and self.preview_path.exists()):
            self.cut_bar.status.setText('Keine Vorschau geladen.')
            return
        if self.mark_in is None or self.mark_out is None:
            self.cut_bar.status.setText('Bitte In- und Out-Punkt setzen (I/O).')
            return
        session = self.services.store.load(self.session_id)
        name = self.cut_bar.name_edit.text().strip() or f'{session.title.replace(" ", "_")}_schnitt'
        out = self.services.store.path(self.session_id) / 'export' / f'{name}.mkv'
        smart = self.cut_bar.smart_check.isChecked()
        self.cut_bar.status.setText(('Smart-Cut' if smart else 'Keyframe-Cut') + ' läuft ...')
        run_bg(self._do_cut(out, smart), self.cut_bar.status.setText)

    async def _do_cut(self, out: Path, smart: bool) -> None:
        assert self.preview_path and self.mark_in is not None and self.mark_out is not None
        progress = lambda p: self.cut_bar.status.setText(f'Schneide: {p * 100:.0f} %')  # noqa: E731
        try:
            if smart:
                await smart_cut(self.preview_path, out, self.mark_in, self.mark_out, progress)
            else:
                await keyframe_cut(self.preview_path, out, self.mark_in, self.mark_out, progress)
        except FfmpegError as e:
            self.cut_bar.status.setText(f'Schnitt fehlgeschlagen: {e}')
            return
        self.cut_bar.status.setText(f'Fertig: {out}')
