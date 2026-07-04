"""Zentrales Player-Panel: Videofläche und Transportleiste.

Wird etappenweise zur zentralen Oberfläche für Livestream, Timeshift und
Aufnahme-Wiedergabe/Schnitt ausgebaut (siehe
plans/2026-07-04-player-livestream-timeshift.md).
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from .controls import TransportBar
from .mpv_widget import MpvWidget


class PlayerPanel(QWidget):
    """Bündelt MpvWidget und TransportBar zum zentralen Player."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.player = MpvWidget()
        self.transport = TransportBar(self.player)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.player, 1)
        layout.addWidget(self.transport)
