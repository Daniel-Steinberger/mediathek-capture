"""Zuordnung Playlist-Position <-> Wanduhrzeit für die Player-Timeline.

Der jeweilige Mapper hängt vom Player-Modus ab: keine Zuordnung (Live-URL
direkt), fester Startzeitpunkt (Aufnahme-Wiedergabe) oder Delegation an die
TimeshiftSource.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol

from ...preview.timeshift import TimeshiftSource


class TimeMapper(Protocol):
    def wall_time_for(self, pos_s: float) -> datetime | None: ...

    def pos_for(self, t: datetime) -> float | None: ...


class NoMapper:
    """Keine verlässliche Wanduhr-Zuordnung (z.B. Live-URL direkt in mpv)."""

    def wall_time_for(self, pos_s: float) -> datetime | None:
        return None

    def pos_for(self, t: datetime) -> float | None:
        return None


class FixedStartMapper:
    """Position 0 entspricht einer bekannten Startzeit (Aufnahme-Wiedergabe)."""

    def __init__(self, start_time: datetime) -> None:
        self.start_time = start_time

    def wall_time_for(self, pos_s: float) -> datetime | None:
        return self.start_time + timedelta(seconds=pos_s)

    def pos_for(self, t: datetime) -> float | None:
        return (t - self.start_time).total_seconds()


class TimeshiftMapper:
    """Delegiert an eine TimeshiftSource (lineares Mapping, geklemmt)."""

    def __init__(self, source: TimeshiftSource) -> None:
        self.source = source

    def wall_time_for(self, pos_s: float) -> datetime | None:
        return self.source.time_at(pos_s)

    def pos_for(self, t: datetime) -> float | None:
        return self.source.pos_for(t)
