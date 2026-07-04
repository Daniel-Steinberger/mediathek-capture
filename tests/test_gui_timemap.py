"""Unit-Tests für die Zeit-Mapper der Player-Timeline (ohne Qt)."""

from datetime import datetime, timedelta, timezone
from typing import cast

from mediathek_capture.gui.player.timemap import FixedStartMapper, NoMapper, TimeshiftMapper
from mediathek_capture.preview.timeshift import TimeshiftSource

T0 = datetime(2026, 7, 3, 12, 0, 0, tzinfo=timezone.utc)


class FakeSource:
    def time_at(self, pos_s: float) -> datetime:
        return T0 + timedelta(seconds=pos_s)

    def pos_for(self, t: datetime) -> float:
        return max(0.0, (t - T0).total_seconds())


class TestMappers:
    def test_no_mapper(self):
        m = NoMapper()
        assert m.wall_time_for(10.0) is None
        assert m.pos_for(T0) is None

    def test_fixed_start_mapper(self):
        m = FixedStartMapper(T0)
        assert m.wall_time_for(90.0) == T0 + timedelta(seconds=90)
        assert m.pos_for(T0 + timedelta(minutes=2)) == 120.0

    def test_timeshift_mapper_delegates(self):
        # Duck-Typing genügt dem Mapper; cast nach Repo-Konvention für Fakes
        m = TimeshiftMapper(cast(TimeshiftSource, FakeSource()))
        assert m.wall_time_for(5.0) == T0 + timedelta(seconds=5)
        assert m.pos_for(T0 + timedelta(seconds=7)) == 7.0
