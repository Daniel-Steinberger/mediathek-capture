"""Tests für den Timeshift-Cache (preview/cache.py)."""

import httpx

from mediathek_capture.models import Rendition
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.preview.cache import TimeshiftCache, seed_from_cache
from mediathek_capture.preview.timeshift import build_timeshift
from mediathek_capture.recorder.past import record_from_past

from .conftest import FakeCdn


def make_channel(cdn):
    from mediathek_capture.models import Channel

    return Channel(id='test', name='Testsender', master_url=cdn.master_url)


async def build_source(cdn, cfg, tmp_path):
    async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
        return await build_timeshift(
            client, ConnectivityMonitor(client), cfg, make_channel(cdn), tmp_path / 'ts'
        )


class TestPrefetch:
    async def test_downloads_segments_around_position(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=990)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            # Position 60 s nach Fensterstart (n=990) -> Segmente um n=1005
            await cache.prefetch(source, client, monitor, cfg, 60.0)

        segs = cache.store.load_segments('test', 'video')
        assert segs and all(s.state == 'done' for s in segs.values())
        # 10 s zurück bei 4-s-Segmenten; vorn an der Live-Kante geklemmt
        assert min(segs) == 990 + (60 - 10) // 4
        assert max(segs) == source.edge_n
        # Audio-Spur wird mitgecacht
        assert cache.store.load_segments('test', 'audio')

    async def test_second_prefetch_skips_downloaded(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=990)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            await cache.prefetch(source, client, monitor, cfg, 60.0)
            before = len([r for r in cdn.requests if '/seg_' in r and 'GET' in r])
            await cache.prefetch(source, client, monitor, cfg, 60.0)
            after = len([r for r in cdn.requests if '/seg_' in r and 'GET' in r])
        assert after == before  # alles schon im Cache

    async def test_rendition_change_resets_cache(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=990)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            await cache.prefetch(source, client, monitor, cfg, 60.0)
        assert cache.store.load_segments('test', 'video')

        other = source.video.model_copy(update={'playlist_url': f'{cdn.BASE}/video-540.m3u8'})
        from dataclasses import replace

        switched = replace(source, video=other)
        session = cache.session_for(switched)  # andere Qualität -> Cache verworfen
        assert session.video is not None
        assert session.video.rendition.playlist_url.endswith('video-540.m3u8')
        assert cache.store.load_segments('test', 'video') == {}


class TestPrefetchEdgeCases:
    async def test_muxed_source_without_audio(self, cfg, tmp_path):
        cdn = FakeCdn(separate_audio=False, oldest_available=995)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(source, client, ConnectivityMonitor(client), cfg, 20.0)
        session = cache.store.load('test')
        assert session.audio is None
        assert cache.store.load_segments('test', 'video')

    async def test_tracks_without_schema_or_anchor_are_skipped(self, cfg, tmp_path):
        from dataclasses import replace

        cdn = FakeCdn(oldest_available=995)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        # Video ohne Zeitanker, Audio ganz ohne Template
        broken_video = source.video_template.model_copy(update={'ref_time': None})
        crippled = replace(source, video_template=broken_video, audio_template=None)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(crippled, client, ConnectivityMonitor(client), cfg, 20.0)
        assert cache.store.load_segments('test', 'video') == {}
        assert cache.store.load_segments('test', 'audio') == {}

    async def test_fmp4_init_is_cached_and_seeded(self, cfg, tmp_path, store, channel):
        cdn = FakeCdn(fmp4=True, oldest_available=995)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(source, client, ConnectivityMonitor(client), cfg, 20.0)
        cached = cache.store.load('test')
        assert cached.video is not None and cached.video.init_local_name == 'init.mp4'

        session = store.create(channel, 'Neu', channel.master_url, source.video, source.audio)
        seed_from_cache(cache, session, store, cdn.seg_time(1000), cdn.seg_time(1004))
        seeded = store.load(session.id)
        assert seeded.video is not None and seeded.video.init_local_name == 'init.mp4'
        assert (store.segment_dir(session.id, 'video') / 'init.mp4').exists()

    async def test_failed_init_download_is_tolerated(self, cfg, tmp_path):
        class FailingInitCdn(FakeCdn):
            def handler(self, request):
                if request.url.path.endswith('init.mp4'):
                    return httpx.Response(404)
                return super().handler(request)

        cdn = FailingInitCdn(fmp4=True, oldest_available=995)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(source, client, ConnectivityMonitor(client), cfg, 20.0)
        cached = cache.store.load('test')
        assert cached.video is not None and cached.video.init_local_name is None
        assert cache.store.load_segments('test', 'video')  # Segmente trotzdem da

    async def test_seed_skips_cache_without_anchor(self, cfg, tmp_path, store, channel):
        cdn = FakeCdn(oldest_available=995)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(source, client, ConnectivityMonitor(client), cfg, 20.0)
        # Zeitanker im Cache kaputt -> Zeitraum nicht zuordenbar
        cached = cache.store.load('test')
        for _kind, track in cached.tracks:
            assert track.template is not None
            track.template.ref_time = None
        cache.store.save(cached)

        session = store.create(channel, 'Neu', channel.master_url, source.video, source.audio)
        assert seed_from_cache(cache, session, store, cdn.seg_time(1000), cdn.seg_time(1004)) == 0

    async def test_seed_with_vanished_init_file(self, cfg, tmp_path, store, channel):
        cdn = FakeCdn(fmp4=True, oldest_available=995)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(source, client, ConnectivityMonitor(client), cfg, 20.0)
        (cache.store.segment_dir('test', 'video') / 'init.mp4').unlink()
        (cache.store.segment_dir('test', 'audio') / 'init.mp4').unlink()

        session = store.create(channel, 'Neu', channel.master_url, source.video, source.audio)
        seed_from_cache(cache, session, store, cdn.seg_time(1000), cdn.seg_time(1004))
        seeded = store.load(session.id)
        assert seeded.video is not None and seeded.video.init_local_name is None


class TestSeeding:
    async def test_seed_copies_into_new_session(self, cfg, tmp_path, store, channel):
        cdn = FakeCdn(oldest_available=990)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            await cache.prefetch(source, client, monitor, cfg, 60.0)

        session = store.create(channel, 'Neu', channel.master_url, source.video, source.audio)
        copied = seed_from_cache(cache, session, store, cdn.seg_time(1002), cdn.seg_time(1006))
        assert copied == 10  # 5 Segmente x 2 Spuren
        segs = store.load_segments(session.id, 'video')
        assert sorted(segs) == [1002, 1003, 1004, 1005, 1006]
        assert all(s.state == 'done' for s in segs.values())
        for s in segs.values():
            assert (store.segment_dir(session.id, 'video') / s.local_name).exists()
        # Template wurde mitgegeben (hilft Backfill sofort)
        loaded = store.load(session.id)
        assert loaded.video is not None and loaded.video.template is not None

    async def test_seed_skips_other_rendition(self, cfg, tmp_path, store, channel):
        cdn = FakeCdn(oldest_available=990)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            await cache.prefetch(source, client, monitor, cfg, 60.0)

        other_video = Rendition(kind='video', playlist_url=f'{cdn.BASE}/video-540.m3u8')
        session = store.create(channel, 'Neu', channel.master_url, other_video, source.audio)
        copied = seed_from_cache(cache, session, store, cdn.seg_time(1002), cdn.seg_time(1006))
        assert copied == 5  # nur die (passende) Audio-Spur
        assert store.load_segments(session.id, 'video') == {}

    def test_seed_without_cache_session(self, tmp_path, store, channel):
        cache = TimeshiftCache(tmp_path / 'cache')
        video = Rendition(kind='muxed', playlist_url='v.m3u8')
        session = store.create(channel, 'Neu', channel.master_url, video, None)
        from .conftest import T0

        assert seed_from_cache(cache, session, store, T0, T0) == 0

    async def test_seed_tolerates_gaps_and_missing_files(self, cfg, tmp_path, store, channel):
        cdn = FakeCdn(oldest_available=990)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(source, client, ConnectivityMonitor(client), cfg, 60.0)
        # eine Cache-Datei von Hand entfernen (z.B. manuell aufgeräumt)
        segs = cache.store.load_segments('test', 'video')
        (cache.store.segment_dir('test', 'video') / segs[1003].local_name).unlink()

        session = store.create(channel, 'Neu', channel.master_url, source.video, source.audio)
        # Zeitraum reicht über den Cache hinaus (Lücken werden übersprungen)
        copied = seed_from_cache(cache, session, store, cdn.seg_time(1002), cdn.seg_time(1012))
        target = store.load_segments(session.id, 'video')
        assert 1003 not in target  # Datei fehlte
        assert copied > 0
        # zweite Übernahme (Session hat jetzt Template): läuft durch
        seed_from_cache(cache, session, store, cdn.seg_time(1002), cdn.seg_time(1006))

    async def test_seed_nothing_matches(self, cfg, tmp_path, store, channel):
        cdn = FakeCdn(separate_audio=False, oldest_available=995)  # Cache ohne Audio-Spur
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            await cache.prefetch(source, client, ConnectivityMonitor(client), cfg, 20.0)

        other_video = Rendition(kind='video', playlist_url=f'{cdn.BASE}/video-540.m3u8')
        audio = Rendition(kind='audio', playlist_url=f'{cdn.BASE}/audio.m3u8')
        session = store.create(channel, 'Neu', channel.master_url, other_video, audio)
        # Video passt nicht (Qualität), Audio existiert im Cache gar nicht
        assert seed_from_cache(cache, session, store, cdn.seg_time(1000), cdn.seg_time(1004)) == 0

    async def test_recording_reuses_cached_segments(self, cfg, tmp_path, store, channel):
        """Kern-Nutzen: eine Aufnahme über gecachte Zeiträume lädt nicht erneut."""
        cdn = FakeCdn(oldest_available=990)
        cache = TimeshiftCache(tmp_path / 'cache')
        source = await build_source(cdn, cfg, tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            await cache.prefetch(source, client, monitor, cfg, 60.0)  # cached 1002..1020

            session = store.create(
                channel,
                'Sendung',
                channel.master_url,
                source.video,
                source.audio,
                target_start=cdn.seg_time(1002),
                target_end=cdn.seg_time(1006),
            )
            seed_from_cache(cache, session, store, cdn.seg_time(1002), cdn.seg_time(1006))
            cdn.requests.clear()
            await record_from_past(session, store, client, monitor, cfg)

        # die geseedeten Segmente wurden nicht erneut vom CDN geholt
        fetched = [r for r in cdn.requests if 'GET' in r and '/video-1080/seg_' in r]
        for n in range(1002, 1006):
            assert not any(f'seg_{n:08d}' in r for r in fetched)
        assert store.load(session.id).status == 'complete'
