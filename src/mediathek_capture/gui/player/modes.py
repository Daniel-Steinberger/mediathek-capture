"""Betriebsmodi des zentralen Players."""

from __future__ import annotations

from enum import Enum


class PlayerMode(Enum):
    IDLE = 'idle'
    FILE = 'file'  # einfache Datei-Wiedergabe (ohne Schnitt-Kontext)
    SESSION = 'session'  # geladene Aufnahme (Schnitt/Export)
    LIVE = 'live'
    TIMESHIFT = 'timeshift'
