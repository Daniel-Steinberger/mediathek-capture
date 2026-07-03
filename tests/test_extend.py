"""Tests für das nachträgliche Erweitern von Aufnahmen (vorne/hinten)."""

from datetime import datetime, timezone

import pytest

from mediathek_capture.models import Rendition, SegmentRef, SegmentTemplate, UrlField
from mediathek_capture.recorder.extend import ExtendError, extend_back, extend_forward
from mediathek_capture.recorder.session import local_name_for

from .conftest import T0


def make_template(cdn, ref_time=T0) -> SegmentTemplate:
    return SegmentTemplate(
        template=f'{cdn.BASE}/video-1080/seg_{{0}}.ts',
        fields=[UrlField(kind='affine', width=8, base=0)],
        seg_duration=cdn.seg_duration,
        ref_n=0,
        ref_time=ref_time,
        media_playlist_url=f'{cdn.BASE}/video-1080.m3u8',
    )


def make_session_with_segments(store, channel, cdn, ns, template=True, ref_time=T0):
    video = Rendition(kind='video', playlist_url=f'{cdn.BASE}/video-1080.m3u8')
    session = store.create(channel, 'Ext', channel.master_url, video, None)
    if template:
        session.video.template = make_template(cdn, ref_time)
    segs = {}
    for n in ns:
        url = f'{cdn.BASE}/video-1080/seg_{n:08d}.ts'
        segs[n] = SegmentRef(
            n=n,
            url=url,
            local_name=local_name_for(n, url),
            duration=cdn.seg_duration,
            state='done',
        )
        (store.segment_dir(session.id, 'video') / segs[n].local_name).write_bytes(b'X')
    store.save_segments(session.id, 'video', segs)
    store.save(session)
    return session


class TestExtendBack:
    async def test_by_seconds(self, cdn, client, monitor, store, cfg, channel):
        cdn.oldest_available = 0
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        results = await extend_back(
            session, store, client, monitor, cfg, seconds=3 * cdn.seg_duration
        )
        assert results['video'] == (3, 0)
        assert sorted(store.load_segments(session.id, 'video')) == list(range(1002, 1010))

    async def test_to_time(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        results = await extend_back(
            session, store, client, monitor, cfg, to_time=cdn.seg_time(1000)
        )
        assert results['video'][0] == 5

    async def test_limited_by_cdn(self, cdn, client, monitor, store, cfg, channel):
        cdn.oldest_available = 1003
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        results = await extend_back(session, store, client, monitor, cfg, seconds=100 * 4)
        added, _missing = results['video']
        assert added == 2  # nur 1003, 1004 sind noch da
        segs = store.load_segments(session.id, 'video')
        assert min(n for n, s in segs.items() if s.state == 'done') == 1003

    async def test_cdn_offers_nothing_older(self, cdn, client, monitor, store, cfg, channel):
        cdn.oldest_available = 1005
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        results = await extend_back(session, store, client, monitor, cfg, seconds=40)
        assert results['video'] == (0, 0)

    async def test_target_not_older_than_existing(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        results = await extend_back(session, store, client, monitor, cfg, seconds=0.5)
        assert results['video'] == (0, 0)

    async def test_without_template_raises(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, [1005], template=False)
        with pytest.raises(ExtendError, match='kein Namensschema'):
            await extend_back(session, store, client, monitor, cfg, seconds=10)

    async def test_without_segments_raises(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, [])
        with pytest.raises(ExtendError, match='keine Segmente'):
            await extend_back(session, store, client, monitor, cfg, seconds=10)

    async def test_to_time_without_anchor_raises(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, [1005], ref_time=None)
        with pytest.raises(ExtendError, match='Zeitanker'):
            await extend_back(session, store, client, monitor, cfg, to_time=T0)

    async def test_download_range_skips_done_segments(
        self, cdn, client, monitor, store, cfg, channel
    ):
        """Der Range-Downloader lädt bereits vorhandene Segmente nicht erneut
        (Schutz bei überlappenden Erweiterungen)."""
        from mediathek_capture.hls.downloader import SegmentDownloader
        from mediathek_capture.recorder.extend import _download_range

        session = make_session_with_segments(store, channel, cdn, [1005, 1006])
        downloader = SegmentDownloader(client, monitor)
        added, missing = await _download_range(
            session, store, downloader, 'video', session.video, [1005, 1006, 1007]
        )
        assert (added, missing) == (1, 0)  # nur 1007 wird geladen


class TestExtendForward:
    async def test_appends_available_segments(self, cdn, client, monitor, store, cfg, channel):
        # Fenster reicht bis 1009; wir haben bis 1007 und hängen 2 an
        session = make_session_with_segments(store, channel, cdn, range(1005, 1008))
        results = await extend_forward(
            session, store, client, monitor, cfg, seconds=2 * cdn.seg_duration
        )
        assert results['video'] == (2, 0)
        assert max(store.load_segments(session.id, 'video')) == 1009

    async def test_counts_missing_beyond_cdn(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        results = await extend_forward(session, store, client, monitor, cfg, seconds=3 * 4)
        added, missing = results['video']
        assert added == 0 and missing == 3  # hinter dem Fenster existiert nichts

    async def test_zero_count(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        results = await extend_forward(session, store, client, monitor, cfg, seconds=0.1)
        assert results['video'] == (0, 0)

    async def test_now_limit_applies(self, cdn, client, monitor, store, cfg, channel):
        """Segmente in der echten Zukunft werden nicht angefragt."""
        now_n = 1010
        real_now = datetime.now(tz=timezone.utc)
        ref = real_now - (now_n + 2) * __import__('datetime').timedelta(seconds=0)  # noqa: F841
        # Zeitanker so wählen, dass "jetzt" ungefähr Segment 1010 entspricht
        from datetime import timedelta

        anchor = real_now - timedelta(seconds=(now_n * cdn.seg_duration))
        session = make_session_with_segments(
            store, channel, cdn, range(1005, 1009), ref_time=anchor
        )
        results = await extend_forward(session, store, client, monitor, cfg, seconds=400)
        added, missing = results['video']
        assert added + missing <= 3  # deutlich weniger als 100 angefragt

    async def test_without_template_raises(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, [1005], template=False)
        with pytest.raises(ExtendError):
            await extend_forward(session, store, client, monitor, cfg, seconds=10)

    async def test_without_segments_raises(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, [])
        with pytest.raises(ExtendError, match='keine Segmente'):
            await extend_forward(session, store, client, monitor, cfg, seconds=10)
