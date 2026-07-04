"""In-/Out-Marken mit Ordnungs-Invarianten und Keyframe-Snap-Hinweis.

Aus der Schnitt-Ansicht extrahiert, damit Player-Panel und Schnittleiste
dieselbe Markenlogik nutzen können.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right

from PySide6.QtCore import QObject, Signal

from .controls import fmt_time


class MarksController(QObject):
    """Hält In-/Out-Marke und Keyframes; erzwingt In < Out."""

    marks_changed = Signal(object, object)  # mark_in, mark_out (float | None)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.mark_in: float | None = None
        self.mark_out: float | None = None
        self.keyframes: list[float] = []

    def set_keyframes(self, times: list[float]) -> None:
        self.keyframes = times

    def clear(self) -> None:
        self.mark_in = self.mark_out = None
        self.marks_changed.emit(None, None)

    def set_in(self, pos: float) -> None:
        self.mark_in = pos
        if self.mark_out is not None and self.mark_out <= pos:
            self.mark_out = None
        self.marks_changed.emit(self.mark_in, self.mark_out)

    def set_out(self, pos: float) -> None:
        self.mark_out = pos
        if self.mark_in is not None and self.mark_in >= pos:
            self.mark_in = None
        self.marks_changed.emit(self.mark_in, self.mark_out)

    def snap_text(self) -> str:
        """Hinweistext, auf welchen Keyframe ein Keyframe-Cut snappen würde."""
        if self.mark_in is None or not self.keyframes:
            return ''
        i = bisect_right(self.keyframes, self.mark_in) - 1
        snap_before = self.keyframes[max(0, i)]
        j = bisect_left(self.keyframes, self.mark_in)
        snap_after = self.keyframes[j] if j < len(self.keyframes) else snap_before
        return (
            f'Keyframe-Cut beginnt beim Keyframe davor: {fmt_time(snap_before)} '
            f'(nächster: {fmt_time(snap_after)}). Framegenau → Smart-Cut aktivieren.'
        )
