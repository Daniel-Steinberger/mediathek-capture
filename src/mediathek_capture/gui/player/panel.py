"""Zentrales Player-Panel: Videofläche, Transportleiste und Schnittleiste.

Die zentrale Oberfläche für Aufnahme-Wiedergabe und Schnitt; Livestream und
Timeshift folgen etappenweise (siehe
plans/2026-07-04-player-livestream-timeshift.md).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLabel, QLineEdit, QVBoxLayout, QWidget

from ...ffmpeg.concat import build_preview
from ...ffmpeg.cut import keyframe_cut, smart_cut
from ...ffmpeg.runner import FfmpegError, keyframe_times
from ...hls.playlist import load_master
from ...models import Channel
from ..services import AppServices, run_bg
from .controls import TransportBar, fmt_time
from .cut_bar import CutBar
from .marks import MarksController
from .modes import PlayerMode
from .mpv_widget import MpvWidget
from .timemap import FixedStartMapper, NoMapper


class PlayerPanel(QWidget):
    """Bündelt MpvWidget, TransportBar und CutBar zum zentralen Player."""

    fullscreen_toggled = Signal()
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
        self._video_info = ''
        self._audio_info = ''

        self.status_line = QLabel('')
        self.status_line.setStyleSheet('color: #909090;')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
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
        self.transport.fullscreen_toggled.connect(self.fullscreen_toggled)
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

    def _set_mode(self, mode: PlayerMode) -> None:
        was_live = self.mode is PlayerMode.LIVE
        self.mode = mode
        self.cut_bar.set_mode(mode)
        if was_live != (mode is PlayerMode.LIVE):
            self.live_state_changed.emit(mode is PlayerMode.LIVE)

    def _reset_playback_context(self) -> None:
        self.session_id = None
        self.preview_path = None
        self._live_channel = None
        self.marks.clear()
        self.marks.set_keyframes([])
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
        """Livestream eines Senders abspielen; Tonspuren werden nachgeladen."""
        self._reset_playback_context()
        self._live_channel = channel
        self.cut_bar.info.setText(f'<b>{channel.name}</b>, Livestream')
        self.cut_bar.status.setText('')
        self._set_mode(PlayerMode.LIVE)
        self.player.play(channel.master_url)
        run_bg(self._load_audio_options(channel), self.cut_bar.status.setText)

    def stop_live(self) -> None:
        self.player.stop()
        self._live_channel = None
        self.cut_bar.info.setText("Keine Aufnahme geladen, in 'Aufnahmen' auf ✂ Schneiden klicken.")
        self._set_mode(PlayerMode.IDLE)

    async def _load_audio_options(self, channel: Channel) -> None:
        master = await load_master(self.services.client, self.services.monitor, channel.master_url)
        self.cut_bar.set_audio_options(master.audios)

    def _on_audio_selected(self, _index: int) -> None:
        self.player.set_audio_language(self.cut_bar.audio_box.currentData())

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
        """Aufnahmestart; ohne Zeit-Mapper (reiner Live-Modus) zählt 'jetzt'."""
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
