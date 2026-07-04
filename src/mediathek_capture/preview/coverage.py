"""Wanduhr-Abdeckung vorhandener Aufnahmen für die Player-Timeline.

Aus den persistierten Segmentlisten wird berechnet, welche Sendezeiträume
eines Senders bereits lokal als Aufnahme vorliegen; die Timeline hinterlegt
diese Bereiche farblich. Rein lokal, kein Netzzugriff.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..models import RecordingSession, SegmentRef, TrackState
from ..recorder.session import SessionStore


@dataclass
class CoverageRange:
    session_id: str
    title: str
    start: datetime
    end: datetime
    complete: bool  # Session hat keine fehlenden Segmente


def _wall_time(seg: SegmentRef, track: TrackState) -> datetime | None:
    if seg.wall_time is not None:
        return seg.wall_time
    if track.template is not None:
        return track.template.time_for(seg.n)
    return None


def _append_range(
    ranges: list[CoverageRange],
    session: RecordingSession,
    track: TrackState,
    run: list[SegmentRef],
    complete: bool,
) -> None:
    start = _wall_time(run[0], track)
    end_base = _wall_time(run[-1], track)
    if start is None or end_base is None:
        return  # ohne Zeitanker nicht auf der Timeline verortbar
    end = end_base + timedelta(seconds=run[-1].duration or 0.0)
    ranges.append(CoverageRange(session.id, session.title, start, end, complete))


def session_coverage(store: SessionStore, channel_id: str) -> list[CoverageRange]:
    """Zusammenhängende, zeitlich verortbare Aufnahme-Bereiche eines Senders."""
    ranges: list[CoverageRange] = []
    for session in store.list_sessions():
        if session.channel_id != channel_id or not session.tracks:
            continue
        kind, track = session.tracks[0]  # Video- (bzw. einzige) Spur genügt
        segs = store.load_segments(session.id, kind)
        complete = not any(s.state == 'missing' for s in segs.values())
        done = [segs[n] for n in sorted(segs) if segs[n].state == 'done']
        run: list[SegmentRef] = []
        for seg in done:
            if run and seg.n != run[-1].n + 1:
                _append_range(ranges, session, track, run, complete)
                run = []
            run.append(seg)
        if run:
            _append_range(ranges, session, track, run, complete)
    ranges.sort(key=lambda r: r.start)
    return ranges
