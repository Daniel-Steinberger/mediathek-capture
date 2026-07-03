"""Schnitt-Ansicht: In-/Out-Punkte setzen, Keyframe-Snap, Export.

Die Wiedergabe läuft über den zentralen Player (Player-Dock); diese Ansicht
steuert In/Out-Marker auf dessen Timeline und startet den Schnitt-Export.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...ffmpeg.concat import build_preview
from ...ffmpeg.cut import keyframe_cut, smart_cut
from ...ffmpeg.runner import FfmpegError, keyframe_times
from ..player.controls import TransportBar, fmt_time
from ..services import AppServices, run_bg


class CutView(QWidget):
    def __init__(
        self, services: AppServices, transport: TransportBar, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.services = services
        self.transport = transport
        self.player = transport.player
        self.session_id: str | None = None
        self.preview_path: Path | None = None
        self.keyframes: list[float] = []
        self.mark_in: float | None = None
        self.mark_out: float | None = None

        self.info = QLabel("Keine Aufnahme geladen, in 'Aufnahmen' auf ✂ Schneiden klicken.")
        self.info.setWordWrap(True)

        in_btn = QPushButton('⟦ In setzen (I)')
        in_btn.clicked.connect(self.set_in)
        out_btn = QPushButton('Out setzen (O) ⟧')
        out_btn.clicked.connect(self.set_out)
        self.in_label = QLabel('In: -')
        self.out_label = QLabel('Out: -')
        self.snap_label = QLabel('')
        self.snap_label.setWordWrap(True)
        goto_in = QPushButton('→ In')
        goto_in.clicked.connect(lambda: self._goto(self.mark_in))
        goto_out = QPushButton('→ Out')
        goto_out.clicked.connect(lambda: self._goto(self.mark_out))

        marks = QHBoxLayout()
        for w in (in_btn, self.in_label, goto_in, out_btn, self.out_label, goto_out):
            marks.addWidget(w)
        marks.addStretch(1)

        self.smart_check = QCheckBox('Framegenau (Smart-Cut: Ränder re-encodieren)')
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText('Dateiname des Schnitts (ohne Endung)')
        export_btn = QPushButton('✂ Schneiden && Exportieren')
        export_btn.clicked.connect(self._export)
        self.status = QLabel('')

        export_row = QHBoxLayout()
        export_row.addWidget(self.smart_check)
        export_row.addWidget(self.name_edit, 1)
        export_row.addWidget(export_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(self.info)
        layout.addLayout(marks)
        layout.addWidget(self.snap_label)
        layout.addLayout(export_row)
        layout.addWidget(self.status)
        layout.addStretch(1)

        for key, fn in (
            ('I', self.set_in),
            ('O', self.set_out),
            (',', lambda: self.player.frame_step(backwards=True)),
            ('.', lambda: self.player.frame_step()),
            ('Space', self.player.toggle_pause),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

    # --- Laden ---

    def load_session(self, session_id: str) -> None:
        self.session_id = session_id
        self.mark_in = self.mark_out = None
        self._update_labels()
        session = self.services.store.load(session_id)
        self.info.setText(f'<b>{session.title}</b>, baue Vorschau ...')
        self.status.setText('')
        run_bg(self._prepare(session_id), self.status.setText)

    async def _prepare(self, session_id: str) -> None:
        session = self.services.store.load(session_id)
        self.preview_path = await build_preview(session, self.services.store)
        self.keyframes = await keyframe_times(str(self.preview_path))
        self.transport.timeline.set_keyframes(self.keyframes)
        self.info.setText(
            f'<b>{session.title}</b>, {self.preview_path.name}, '
            f'{len(self.keyframes)} Keyframes. Mit I/O In- und Out-Punkt setzen, '
            f"',' / '.' für Frame-Schritte."
        )
        self.player.play(str(self.preview_path))

    # --- Marker ---

    def set_in(self) -> None:
        self.mark_in = self.player.position_s
        if self.mark_out is not None and self.mark_out <= self.mark_in:
            self.mark_out = None
        self._update_labels()

    def set_out(self) -> None:
        self.mark_out = self.player.position_s
        if self.mark_in is not None and self.mark_in >= self.mark_out:
            self.mark_in = None
        self._update_labels()

    def _goto(self, t: float | None) -> None:
        if t is not None:
            self.player.seek(t)

    def _update_labels(self) -> None:
        self.in_label.setText(
            f'In: {fmt_time(self.mark_in)}' if self.mark_in is not None else 'In: -'
        )
        self.out_label.setText(
            f'Out: {fmt_time(self.mark_out)}' if self.mark_out is not None else 'Out: -'
        )
        self.transport.timeline.set_marks(self.mark_in, self.mark_out)
        self._update_snap_info()

    def _update_snap_info(self) -> None:
        if self.mark_in is None or not self.keyframes:
            self.snap_label.setText('')
            return
        i = bisect_right(self.keyframes, self.mark_in) - 1
        snap_before = self.keyframes[max(0, i)]
        j = bisect_left(self.keyframes, self.mark_in)
        snap_after = self.keyframes[j] if j < len(self.keyframes) else snap_before
        self.snap_label.setText(
            f'Keyframe-Cut beginnt beim Keyframe davor: {fmt_time(snap_before)} '
            f'(nächster: {fmt_time(snap_after)}). Framegenau → Smart-Cut aktivieren.'
        )

    # --- Export ---

    def _export(self) -> None:
        if not (self.session_id and self.preview_path and self.preview_path.exists()):
            self.status.setText('Keine Vorschau geladen.')
            return
        if self.mark_in is None or self.mark_out is None:
            self.status.setText('Bitte In- und Out-Punkt setzen (I/O).')
            return
        session = self.services.store.load(self.session_id)
        name = self.name_edit.text().strip() or f'{session.title.replace(" ", "_")}_schnitt'
        out = self.services.store.path(self.session_id) / 'export' / f'{name}.mkv'
        smart = self.smart_check.isChecked()
        self.status.setText(('Smart-Cut' if smart else 'Keyframe-Cut') + ' läuft ...')
        run_bg(self._do_cut(out, smart), self.status.setText)

    async def _do_cut(self, out: Path, smart: bool) -> None:
        assert self.preview_path and self.mark_in is not None and self.mark_out is not None
        progress = lambda p: self.status.setText(f'Schneide: {p * 100:.0f} %')  # noqa: E731
        try:
            if smart:
                await smart_cut(self.preview_path, out, self.mark_in, self.mark_out, progress)
            else:
                await keyframe_cut(self.preview_path, out, self.mark_in, self.mark_out, progress)
        except FfmpegError as e:
            self.status.setText(f'Schnitt fehlgeschlagen: {e}')
            return
        self.status.setText(f'Fertig: {out}')
