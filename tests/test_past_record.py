"""Tests für Aufnahmen mit Startpunkt in der Vergangenheit (recorder/past.py)."""

from datetime import datetime, timedelta

import httpx
import pytest

from mediathek_capture.models import Rendition
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.recorder import past as past_mod
from mediathek_capture.recorder.extend import ExtendError
from mediathek_capture.recorder.live import LiveRecorder
from mediathek_capture.recorder.past import record_from_past

from .conftest import FakeCdn


def make_past_session(store, channel, cdn, start, end, audio=False):
    video = Rendition(
        kind='video' if audio else 'muxed', playlist_url=f'{cdn.BASE}/video-1080.m3u8'
    )
    audio_r = Rendition(kind='audio', playlist_url=f'{cdn.BASE}/audio.m3u8') if audio else None
    return store.create(
        channel, 'Past', channel.master_url, video, audio_r, target_start=start, target_end=end
    )


class TestHistoric:
    """Fall B: Ende liegt in der Vergangenheit, kein LiveRecorder."""

    async def test_download_within_window(self, cdn, client, monitor, store, cfg, channel):
        session = make_past_session(store, channel, cdn, cdn.seg_time(1002), cdn.seg_time(1006))
        progress = []
        result = await record_from_past(
            session,
            store,
            client,
            monitor,
            cfg,
            on_progress=lambda kind, done, total: progress.append((kind, done, total)),
        )
        segs = store.load_segments(session.id, 'video')
        assert sorted(segs) == [1002, 1003, 1004, 1005]
        assert all(s.state == 'done' and s.wall_time is not None for s in segs.values())
        assert result.status == 'complete'
        assert (store.path(session.id) / 'local_video.m3u8').exists()
        assert progress

    async def test_probing_clamps_start(self, cdn, client, monitor, store, cfg, channel):
        cdn.oldest_available = 995
        session = make_past_session(store, channel, cdn, cdn.seg_time(980), cdn.seg_time(1004))
        await record_from_past(session, store, client, monitor, cfg)
        segs = store.load_segments(session.id, 'video')
        assert min(segs) == 995
        assert max(segs) == 1003

    async def test_gap_marks_partial(self, cdn, client, monitor, store, cfg, channel):
        cdn.gaps = {1003}
        session = make_past_session(store, channel, cdn, cdn.seg_time(1002), cdn.seg_time(1006))
        result = await record_from_past(session, store, client, monitor, cfg)
        assert result.status == 'partial'
        assert store.load_segments(session.id, 'video')[1003].state == 'missing'

    async def test_range_no_longer_available(self, cdn, client, monitor, store, cfg, channel):
        cdn.oldest_available = 1000
        session = make_past_session(store, channel, cdn, cdn.seg_time(900), cdn.seg_time(950))
        with pytest.raises(ExtendError, match='nicht mehr auf dem CDN'):
            await record_from_past(session, store, client, monitor, cfg)

    async def test_both_tracks_downloaded(self, cdn, client, monitor, store, cfg, channel):
        session = make_past_session(
            store, channel, cdn, cdn.seg_time(1002), cdn.seg_time(1005), audio=True
        )
        await record_from_past(session, store, client, monitor, cfg)
        assert sorted(store.load_segments(session.id, 'video')) == [1002, 1003, 1004]
        assert sorted(store.load_segments(session.id, 'audio')) == [1002, 1003, 1004]

    async def test_without_pdt_no_anchor(self, store, cfg, channel):
        cdn = FakeCdn(with_pdt=False)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            session = make_past_session(store, channel, cdn, cdn.seg_time(1002), cdn.seg_time(1005))
            with pytest.raises(ExtendError, match='Zeitanker'):
                await record_from_past(session, store, client, ConnectivityMonitor(client), cfg)

    async def test_unrecognized_schema(self, store, cfg, channel):
        class BrokenVideoCdn(FakeCdn):
            def _media(self, kind: str) -> str:
                segs = ''.join(
                    f'#EXTINF:4,\n{self.BASE}/{kind}/{name}.ts\n'
                    for name in ('alpha', 'beta', 'gamma')
                )
                return f'#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:1000\n{segs}'

        cdn = BrokenVideoCdn()
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            session = make_past_session(store, channel, cdn, cdn.seg_time(1002), cdn.seg_time(1005))
            with pytest.raises(ExtendError, match='Namensschema'):
                await record_from_past(session, store, client, ConnectivityMonitor(client), cfg)

    async def test_probing_confirms_start_available(
        self, cdn, client, monitor, store, cfg, channel
    ):
        # Start vor dem Fenster, aber CDN reicht weit genug zurück -> keine Klemmung
        cdn.oldest_available = 0
        session = make_past_session(store, channel, cdn, cdn.seg_time(990), cdn.seg_time(1004))
        await record_from_past(session, store, client, monitor, cfg)
        assert min(store.load_segments(session.id, 'video')) == 990

    async def test_failed_init_download_is_tolerated(self, store, cfg, channel):
        class FailingInitCdn(FakeCdn):
            def handler(self, request):
                if request.url.path.endswith('init.mp4'):
                    import httpx as _httpx

                    return _httpx.Response(404)
                return super().handler(request)

        cdn = FailingInitCdn(fmp4=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            session = make_past_session(store, channel, cdn, cdn.seg_time(1002), cdn.seg_time(1005))
            result = await record_from_past(
                session, store, client, ConnectivityMonitor(client), cfg
            )
        assert result.video is not None
        assert result.video.init_local_name is None  # Init fehlgeschlagen, Segmente trotzdem da

    async def test_fmp4_init_is_fetched(self, store, cfg, channel):
        cdn = FakeCdn(fmp4=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            session = make_past_session(store, channel, cdn, cdn.seg_time(1002), cdn.seg_time(1005))
            result = await record_from_past(
                session, store, client, ConnectivityMonitor(client), cfg
            )
        assert result.video is not None
        assert result.video.init_local_name == 'init.mp4'
        assert (store.segment_dir(session.id, 'video') / 'init.mp4').read_bytes() == b'INIT'


@pytest.fixture
def fast_recorder(monkeypatch):
    async def fast_sleep(self, seconds):
        import asyncio

        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=0.01)
        except TimeoutError:
            pass

    monkeypatch.setattr(LiveRecorder, '_sleep_or_stop', fast_sleep)


class TestLiveWithBackfill:
    """Fall A: Ende offen oder in der Zukunft, LiveRecorder + Backfill danach."""

    async def test_records_live_then_backfills(
        self, cdn, client, monitor, store, cfg, channel, fast_recorder
    ):
        cdn.endlist = True
        session = make_past_session(store, channel, cdn, cdn.seg_time(995), None)
        result = await record_from_past(session, store, client, monitor, cfg)
        segs = store.load_segments(session.id, 'video')
        assert min(segs) == 995  # Anfang rückwirkend ergänzt
        assert max(segs) == 1009
        assert result.status == 'complete'

    async def test_future_end_uses_recorder_hook(
        self, cdn, client, monitor, store, cfg, channel, fast_recorder
    ):
        cdn.endlist = True
        end = datetime.now().astimezone() + timedelta(hours=1)
        session = make_past_session(store, channel, cdn, cdn.seg_time(1002), end)
        hook_calls = []

        def make_recorder(sess):
            hook_calls.append(sess.id)
            return LiveRecorder(sess, store, client, monitor, cfg)

        await record_from_past(session, store, client, monitor, cfg, make_recorder=make_recorder)
        assert hook_calls == [session.id]

    async def test_backfill_error_does_not_fail_recording(
        self, cdn, client, monitor, store, cfg, channel, fast_recorder, monkeypatch
    ):
        cdn.endlist = True

        async def boom(*a, **kw):
            raise ExtendError('kaputt')

        monkeypatch.setattr(past_mod, 'extend_back', boom)
        session = make_past_session(store, channel, cdn, cdn.seg_time(995), None)
        result = await record_from_past(session, store, client, monitor, cfg)
        assert result.status == 'complete'  # Aufnahme selbst bleibt erfolgreich
