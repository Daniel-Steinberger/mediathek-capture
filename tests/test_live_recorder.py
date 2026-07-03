"""End-to-End-Tests des LiveRecorders gegen das Fake-CDN."""

import asyncio

import pytest

from mediathek_capture.models import Rendition
from mediathek_capture.recorder import live as live_mod
from mediathek_capture.recorder.live import LiveRecorder

from .conftest import FakeCdn, make_client_for


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch):
    """Poll-/Fehler-Wartezeiten für Tests auf Millisekunden drücken."""

    async def fast_sleep(self, seconds):
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=0.01)
        except TimeoutError:
            pass

    monkeypatch.setattr(LiveRecorder, '_sleep_or_stop', fast_sleep)


def make_recorder(cdn, client, monitor, store, cfg, channel, audio=True, **session_kw):
    video = Rendition(
        kind='video' if audio else 'muxed',
        playlist_url=f'{cdn.BASE}/video-1080.m3u8',
        resolution='1920x1080',
    )
    audio_r = (
        Rendition(kind='audio', playlist_url=f'{cdn.BASE}/audio.m3u8', language='de')
        if audio
        else None
    )
    session = store.create(channel, 'Test', cdn.master_url, video, audio_r, **session_kw)
    return session, LiveRecorder(session, store, client, monitor, cfg)


class TestRecording:
    async def test_records_window_from_target_start(
        self, cdn, client, monitor, store, cfg, channel
    ):
        cdn.endlist = True
        session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            target_start=cdn.seg_time(cdn.window_start + 5),
        )
        await recorder.run()
        segs = store.load_segments(session.id, 'video')
        assert sorted(segs) == list(range(1005, 1010))
        assert all(s.state == 'done' for s in segs.values())
        assert session.status == 'complete'
        assert session.video.template is not None
        # Segmentdateien und lokale Playlists existieren
        assert (store.segment_dir(session.id, 'video') / segs[1005].local_name).exists()
        assert (store.path(session.id) / 'local_video.m3u8').exists()
        assert (store.path(session.id) / 'local_audio.m3u8').exists()

    async def test_live_edge_without_target_start(self, cdn, client, monitor, store, cfg, channel):
        # PDTs liegen in der Vergangenheit -> ohne target_start greift der
        # Fallback "letzte 3 Segmente" nicht (PDT vorhanden), also nichts vor
        # created_at. Wir setzen created_at passend in die Fenstermitte.
        cdn.endlist = True
        session, recorder = make_recorder(cdn, client, monitor, store, cfg, channel, audio=False)
        session.created_at = cdn.seg_time(cdn.window_start + 8)
        await recorder.run()
        segs = store.load_segments(session.id, 'video')
        assert sorted(segs) == [1008, 1009]

    async def test_stop_during_live(self, cdn, client, monitor, store, cfg, channel):
        session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            audio=False,
            target_start=cdn.seg_time(cdn.window_start + 9),
        )
        task = asyncio.create_task(recorder.run())
        await asyncio.sleep(0.15)
        cdn.advance(2)  # Live-Fortschritt
        await asyncio.sleep(0.15)
        recorder.stop()
        await task
        segs = store.load_segments(session.id, 'video')
        assert max(segs) >= 1010  # neue Segmente nach advance() kamen an
        assert session.status == 'complete'

    async def test_duration_deadline_stops(self, cdn, client, monitor, store, cfg, channel):
        session, recorder = make_recorder(cdn, client, monitor, store, cfg, channel, audio=False)
        session.created_at = cdn.seg_time(cdn.window_start + 9)
        await asyncio.wait_for(recorder.run(duration_s=0.2), timeout=5)
        assert session.status in ('complete', 'partial')

    async def test_missing_segment_marks_partial(self, cdn, client, monitor, store, cfg, channel):
        cdn.endlist = True
        cdn.gaps.add(1007)
        session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            audio=False,
            target_start=cdn.seg_time(1005),
        )
        await recorder.run()
        segs = store.load_segments(session.id, 'video')
        assert segs[1007].state == 'missing'
        assert session.status == 'partial'

    async def test_playlist_errors_are_retried(self, cdn, client, monitor, store, cfg, channel):
        cdn.playlist_failures = 2
        cdn.endlist = True
        session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            audio=False,
            target_start=cdn.seg_time(1008),
        )
        await asyncio.wait_for(recorder.run(), timeout=5)
        assert sorted(store.load_segments(session.id, 'video')) == [1008, 1009]

    async def test_token_query_is_refreshed(self, cdn, client, monitor, store, cfg, channel):
        cdn.query = 'tok=alt'
        session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            audio=False,
            target_start=cdn.seg_time(1009),
        )
        task = asyncio.create_task(recorder.run())
        await asyncio.sleep(0.1)
        cdn.query = 'tok=neu'
        cdn.advance(1)
        await asyncio.sleep(0.2)
        recorder.stop()
        await task
        assert session.video.template.query == 'tok=neu'

    async def test_backfill_after_window_jump(self, cdn, client, monitor, store, cfg, channel):
        """Nach einem 'Ausfall' (Fenster springt) wird die Lücke nachgeladen."""
        session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            audio=False,
            target_start=cdn.seg_time(1008),
        )
        task = asyncio.create_task(recorder.run())
        await asyncio.sleep(0.15)
        cdn.advance(15)  # Fenster springt über die bekannte Position hinaus
        await asyncio.sleep(0.3)
        recorder.stop()
        await task
        segs = store.load_segments(session.id, 'video')
        # lückenlos von 1008 bis mindestens Fensterstart nach dem Sprung
        assert sorted(segs) == list(range(1008, max(segs) + 1))

    async def test_schema_failure_falls_back_to_sequence(
        self, cdn, client, monitor, store, cfg, channel, monkeypatch
    ):
        from mediathek_capture.probing.schema import SchemaNotRecognized

        def boom(media):
            raise SchemaNotRecognized('test')

        monkeypatch.setattr(live_mod, 'detect_template', boom)
        cdn.endlist = True
        session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            audio=False,
            target_start=cdn.seg_time(1008),
        )
        await recorder.run()
        assert session.video.template is None
        assert sorted(store.load_segments(session.id, 'video')) == [1008, 1009]

    async def test_forbidden_segment_retries_then_missing(
        self, monitor, store, cfg, channel, monkeypatch
    ):
        import httpx

        cdn = FakeCdn(endlist=True)
        original = cdn.handler

        def handler(request):
            if 'seg_00001009' in request.url.path and request.method == 'GET':
                return httpx.Response(403)
            return original(request)

        async with make_client_for(handler) as client:
            from mediathek_capture.net import ConnectivityMonitor

            monitor = ConnectivityMonitor(client)
            session, recorder = make_recorder(
                cdn,
                client,
                monitor,
                store,
                cfg,
                channel,
                audio=False,
                target_start=cdn.seg_time(1008),
            )
            await recorder.run()
        segs = store.load_segments(session.id, 'video')
        assert segs[1008].state == 'done'
        assert segs[1009].state == 'missing'
        assert session.status == 'partial'


class TestInitSegment:
    async def test_fmp4_init_is_downloaded(self, monitor, store, cfg, channel, monkeypatch):
        import httpx

        cdn = FakeCdn(endlist=True)
        original = cdn.handler

        def handler(request):
            if request.url.path.endswith('/init.mp4'):
                return httpx.Response(200, content=b'INIT')
            resp = original(request)
            if request.url.path.endswith('video-1080.m3u8'):
                text = resp.text.replace(
                    '#EXT-X-MEDIA-SEQUENCE',
                    f'#EXT-X-MAP:URI="{cdn.BASE}/init.mp4"\n#EXT-X-MEDIA-SEQUENCE',
                )
                return httpx.Response(200, text=text)
            return resp

        async with make_client_for(handler) as client:
            from mediathek_capture.net import ConnectivityMonitor

            monitor = ConnectivityMonitor(client)
            session, recorder = make_recorder(
                cdn,
                client,
                monitor,
                store,
                cfg,
                channel,
                audio=False,
                target_start=cdn.seg_time(1009),
            )
            await recorder.run()
        assert session.video.init_local_name == 'init.mp4'
        assert (store.segment_dir(session.id, 'video') / 'init.mp4').read_bytes() == b'INIT'


class TestRemainingBranches:
    async def test_no_pdt_records_last_three(self, monitor, store, cfg, channel):
        """Ohne PROGRAM-DATE-TIME startet die Aufnahme mit den letzten 3
        Segmenten des Fensters."""
        cdn = FakeCdn(endlist=True, with_pdt=False)
        async with make_client_for(cdn.handler) as client:
            from mediathek_capture.net import ConnectivityMonitor

            monitor = ConnectivityMonitor(client)
            session, recorder = make_recorder(
                cdn, client, monitor, store, cfg, channel, audio=False
            )
            await recorder.run()
        segs = store.load_segments(session.id, 'video')
        assert sorted(segs) == [1007, 1008, 1009]

    async def test_schema_failure_second_iteration_skips_detection(
        self, cdn, client, monitor, store, cfg, channel, monkeypatch
    ):
        from mediathek_capture.probing.schema import SchemaNotRecognized
        from mediathek_capture.recorder import live as live_mod

        calls = 0

        def boom(media):
            nonlocal calls
            calls += 1
            raise SchemaNotRecognized('test')

        monkeypatch.setattr(live_mod, 'detect_template', boom)
        _session, recorder = make_recorder(
            cdn,
            client,
            monitor,
            store,
            cfg,
            channel,
            audio=False,
            target_start=cdn.seg_time(1008),
        )
        task = asyncio.create_task(recorder.run())
        await asyncio.sleep(0.2)  # mehrere Poll-Iterationen
        recorder.stop()
        await task
        assert calls == 1  # Erkennung wird nach Fehlschlag nicht wiederholt

    async def test_init_segment_not_redownloaded(self, monitor, store, cfg, channel):
        import httpx

        cdn = FakeCdn()
        original = cdn.handler
        init_downloads = 0

        def handler(request):
            nonlocal init_downloads
            if request.url.path.endswith('/init.mp4'):
                init_downloads += 1
                return httpx.Response(200, content=b'INIT')
            resp = original(request)
            if request.url.path.endswith('video-1080.m3u8'):
                text = resp.text.replace(
                    '#EXT-X-MEDIA-SEQUENCE',
                    f'#EXT-X-MAP:URI="{cdn.BASE}/init.mp4"\n#EXT-X-MEDIA-SEQUENCE',
                )
                return httpx.Response(200, text=text)
            return resp

        async with make_client_for(handler) as client:
            from mediathek_capture.net import ConnectivityMonitor

            monitor = ConnectivityMonitor(client)
            _session, recorder = make_recorder(
                cdn,
                client,
                monitor,
                store,
                cfg,
                channel,
                audio=False,
                target_start=cdn.seg_time(1009),
            )
            task = asyncio.create_task(recorder.run())
            await asyncio.sleep(0.2)  # mehrere Iterationen
            recorder.stop()
            await task
        assert init_downloads == 1

    async def test_init_segment_download_failure_is_tolerated(self, monitor, store, cfg, channel):
        import httpx

        cdn = FakeCdn(endlist=True)
        original = cdn.handler

        def handler(request):
            if request.url.path.endswith('/init.mp4'):
                return httpx.Response(404)
            resp = original(request)
            if request.url.path.endswith('video-1080.m3u8'):
                text = resp.text.replace(
                    '#EXT-X-MEDIA-SEQUENCE',
                    f'#EXT-X-MAP:URI="{cdn.BASE}/init.mp4"\n#EXT-X-MEDIA-SEQUENCE',
                )
                return httpx.Response(200, text=text)
            return resp

        async with make_client_for(handler) as client:
            from mediathek_capture.net import ConnectivityMonitor

            monitor = ConnectivityMonitor(client)
            session, recorder = make_recorder(
                cdn,
                client,
                monitor,
                store,
                cfg,
                channel,
                audio=False,
                target_start=cdn.seg_time(1009),
            )
            await recorder.run()
        assert session.video.init_local_name is None  # fehlgeschlagen, kein Name gesetzt
