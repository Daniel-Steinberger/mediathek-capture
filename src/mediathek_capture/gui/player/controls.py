"""Transportleiste und Timeline mit In-/Out-Markern für den Player."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .mpv_widget import MpvWidget


def fmt_time(seconds: float) -> str:
    s = max(0, int(seconds))
    ms = int((max(0.0, seconds) - s) * 1000)
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f'{h:d}:{m:02d}:{sec:02d}.{ms:03d}'


class TimelineWidget(QWidget):
    """Zeitleiste mit Abspielposition, In/Out-Markern und Keyframe-Ticks."""

    seek_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.duration = 0.0
        self.position = 0.0
        self.mark_in: float | None = None
        self.mark_out: float | None = None
        self.keyframes: list[float] = []

    def set_duration(self, d: float) -> None:
        self.duration = max(0.0, d)
        self.update()

    def set_position(self, p: float) -> None:
        self.position = p
        self.update()

    def set_marks(self, mark_in: float | None, mark_out: float | None) -> None:
        self.mark_in, self.mark_out = mark_in, mark_out
        self.update()

    def set_keyframes(self, times: list[float]) -> None:
        self.keyframes = times
        self.update()

    def _x_for(self, t: float) -> int:
        if self.duration <= 0:
            return 0
        return int(t / self.duration * (self.width() - 1))

    def _t_for(self, x: int) -> float:
        if self.width() <= 1:
            return 0.0
        return max(0.0, min(1.0, x / (self.width() - 1))) * self.duration

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.duration > 0:
            self.seek_requested.emit(self._t_for(int(event.position().x())))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self.duration > 0:
            self.seek_requested.emit(self._t_for(int(event.position().x())))

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor('#202020'))

        # Auswahl zwischen In und Out
        if self.mark_in is not None or self.mark_out is not None:
            x1 = self._x_for(self.mark_in or 0.0)
            x2 = self._x_for(self.mark_out if self.mark_out is not None else self.duration)
            p.fillRect(min(x1, x2), 0, abs(x2 - x1), h, QColor(70, 130, 180, 90))

        # Keyframe-Ticks (unten)
        p.setPen(QPen(QColor('#707070'), 1))
        for t in self.keyframes:
            x = self._x_for(t)
            p.drawLine(x, h - 8, x, h)

        # In/Out-Marker
        if self.mark_in is not None:
            x = self._x_for(self.mark_in)
            p.setPen(QPen(QColor('#4caf50'), 2))
            p.drawLine(x, 0, x, h)
        if self.mark_out is not None:
            x = self._x_for(self.mark_out)
            p.setPen(QPen(QColor('#f44336'), 2))
            p.drawLine(x, 0, x, h)

        # Abspielposition
        x = self._x_for(self.position)
        p.setPen(QPen(QColor('#ffffff'), 2))
        p.drawLine(x, 0, x, h)
        p.end()


class TransportBar(QWidget):
    """Play/Pause, Frame-Steps, Mute, Vollbild, Zeitanzeige, steuert ein MpvWidget."""

    fullscreen_toggled = Signal()

    def __init__(self, player: MpvWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.player = player
        self.timeline = TimelineWidget()
        self.timeline.seek_requested.connect(self.player.seek)

        self.play_btn = QPushButton('⏯')
        self.play_btn.setFixedWidth(40)
        self.play_btn.clicked.connect(self.player.toggle_pause)
        back_frame = QPushButton('◀|')
        back_frame.setToolTip('Ein Frame zurück (,)')
        back_frame.setFixedWidth(36)
        back_frame.clicked.connect(lambda: self.player.frame_step(backwards=True))
        fwd_frame = QPushButton('|▶')
        fwd_frame.setToolTip('Ein Frame vor (.)')
        fwd_frame.setFixedWidth(36)
        fwd_frame.clicked.connect(lambda: self.player.frame_step())
        back5 = QPushButton('-5s')
        back5.setFixedWidth(40)
        back5.clicked.connect(lambda: self.player.seek_relative(-5))
        fwd5 = QPushButton('+5s')
        fwd5.setFixedWidth(40)
        fwd5.clicked.connect(lambda: self.player.seek_relative(5))
        self.mute_btn = QPushButton('🔇')
        self.mute_btn.setFixedWidth(36)
        self.mute_btn.setToolTip('Stummschalten (M)')
        self.mute_btn.clicked.connect(self.player.toggle_mute)
        self.fullscreen_btn = QPushButton('⛶')
        self.fullscreen_btn.setFixedWidth(36)
        self.fullscreen_btn.setToolTip('Vollbild (F), Esc beendet')
        self.fullscreen_btn.clicked.connect(self.fullscreen_toggled)

        self.time_label = QLabel('0:00:00.000 / 0:00:00.000')
        self.time_label.setStyleSheet('font-family: monospace;')

        buttons = QHBoxLayout()
        for btn in (
            self.play_btn,
            back5,
            back_frame,
            fwd_frame,
            fwd5,
            self.mute_btn,
            self.fullscreen_btn,
        ):
            buttons.addWidget(btn)
        buttons.addStretch(1)
        buttons.addWidget(self.time_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.timeline)
        layout.addLayout(buttons)

        self._duration = 0.0
        self.player.position_changed.connect(self._on_position, Qt.ConnectionType.QueuedConnection)
        self.player.duration_changed.connect(self._on_duration, Qt.ConnectionType.QueuedConnection)

    def _on_position(self, pos: float) -> None:
        self.timeline.set_position(pos)
        self.time_label.setText(f'{fmt_time(pos)} / {fmt_time(self._duration)}')

    def _on_duration(self, dur: float) -> None:
        self._duration = dur
        self.timeline.set_duration(dur)
