"""Tests für die Timeline-Abdeckung vorhandener Aufnahmen (preview/coverage.py)."""

from datetime import timedelta

from mediathek_capture.models import Channel, Rendition, SegmentRef
from mediathek_capture.preview.coverage import session_coverage
from mediathek_capture.recorder.session import local_name_for

from .conftest import T0
from .test_extend import make_template


def add_segments(store, session, cdn, ns, wall_time=True, missing=frozenset()):
    segs = {}
    for n in ns:
        url = f'{cdn.BASE}/video-1080/seg_{n:08d}.ts'
        segs[n] = SegmentRef(
            n=n,
            url=url,
            local_name=local_name_for(n, url),
            duration=cdn.seg_duration,
            wall_time=cdn.seg_time(n) if wall_time else None,
            state='missing' if n in missing else 'done',
        )
    store.save_segments(session.id, 'video', segs)


def make_session(store, channel, cdn, title='Cov', template=True):
    video = Rendition(kind='muxed', playlist_url=f'{cdn.BASE}/video-1080.m3u8')
    session = store.create(channel, title, channel.master_url, video, None)
    if template:
        assert session.video is not None
        session.video.template = make_template(cdn)
    store.save(session)
    return session


class TestSessionCoverage:
    def test_contiguous_run_becomes_one_range(self, store, channel, cdn):
        session = make_session(store, channel, cdn)
        add_segments(store, session, cdn, range(1000, 1005))
        ranges = session_coverage(store, channel.id)
        assert len(ranges) == 1
        r = ranges[0]
        assert r.session_id == session.id and r.title == 'Cov'
        assert r.start == cdn.seg_time(1000)
        assert r.end == cdn.seg_time(1004) + timedelta(seconds=cdn.seg_duration)
        assert r.complete

    def test_gap_splits_into_two_ranges(self, store, channel, cdn):
        session = make_session(store, channel, cdn)
        add_segments(store, session, cdn, range(1000, 1010), missing={1004, 1005})
        ranges = session_coverage(store, channel.id)
        assert [(r.start, r.end) for r in ranges] == [
            (cdn.seg_time(1000), cdn.seg_time(1004)),
            (cdn.seg_time(1006), cdn.seg_time(1010)),
        ]
        assert all(not r.complete for r in ranges)

    def test_wall_time_fallback_via_template(self, store, channel, cdn):
        session = make_session(store, channel, cdn)
        add_segments(store, session, cdn, range(1000, 1003), wall_time=False)
        ranges = session_coverage(store, channel.id)
        assert ranges and ranges[0].start == T0 + timedelta(seconds=1000 * cdn.seg_duration)

    def test_without_anchor_skipped(self, store, channel, cdn):
        session = make_session(store, channel, cdn, template=False)
        add_segments(store, session, cdn, range(1000, 1003), wall_time=False)
        assert session_coverage(store, channel.id) == []

    def test_session_with_only_missing_segments(self, store, channel, cdn):
        session = make_session(store, channel, cdn)
        add_segments(store, session, cdn, range(1000, 1003), missing={1000, 1001, 1002})
        assert session_coverage(store, channel.id) == []

    def test_other_channel_and_empty_sessions_filtered(self, store, channel, cdn):
        other = Channel(id='anders', name='Anders', master_url=cdn.master_url)
        make_session(store, other, cdn)
        store.create(channel, 'Leer', channel.master_url, None, None)  # keine Spuren
        assert session_coverage(store, channel.id) == []

    def test_ranges_sorted_across_sessions(self, store, channel, cdn):
        late = make_session(store, channel, cdn, title='Spät')
        add_segments(store, late, cdn, range(1100, 1103))
        early = make_session(store, channel, cdn, title='Früh')
        add_segments(store, early, cdn, range(1000, 1003))
        titles = [r.title for r in session_coverage(store, channel.id)]
        assert titles == ['Früh', 'Spät']
