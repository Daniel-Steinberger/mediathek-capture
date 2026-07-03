"""Gezielte Tests für Randfälle der Kernmodule (Coverage-Lücken)."""

import asyncio

import httpx
import pytest

from mediathek_capture.hls.playlist import load_master
from mediathek_capture.models import Rendition
from mediathek_capture.net import ConnectivityMonitor, make_client
from mediathek_capture.probing.schema import SchemaNotRecognized, detect_template
from mediathek_capture.recorder.extend import extend_back, extend_forward
from mediathek_capture.recorder.live import LiveRecorder
from mediathek_capture.search.ranking import search_epg
from tests.conftest import make_client_for
from tests.test_extend import make_session_with_segments
from tests.test_prober import FakeProber
from tests.test_ranking import entry
from tests.test_schema import make_media


class TestNetGaps:
    def test_make_client_configures_timeouts(self):
        client = make_client(1.5, 2.5)
        assert client.timeout.connect == 1.5
        assert client.timeout.read == 2.5

    async def test_state_change_callback_errors_are_swallowed(self):
        def handler(request):
            return httpx.Response(204)

        async with make_client_for(handler) as client:
            monitor = ConnectivityMonitor(client)

            def bad_callback(online):
                raise RuntimeError('kaputt')

            monitor.on_state_change.append(bad_callback)
            for _ in range(monitor.FAIL_THRESHOLD):
                monitor.report_failure()  # löst Offline + Callback aus
            await asyncio.wait_for(monitor.wait_online(), timeout=2)

    async def test_probe_succeeds_first_try(self):
        async with make_client_for(lambda r: httpx.Response(204)) as client:
            monitor = ConnectivityMonitor(client)
            monitor.PROBE_INTERVAL_S = 0.01
            for _ in range(monitor.FAIL_THRESHOLD):
                monitor.report_failure()
            await asyncio.wait_for(monitor.wait_online(), timeout=2)
            assert monitor.is_online


class TestDownloaderRetrySleep:
    async def test_retry_delays_are_slept(self, tmp_path, monkeypatch):
        import mediathek_capture.hls.downloader as dlmod
        from mediathek_capture.hls.downloader import SegmentDownloader

        monkeypatch.setattr(dlmod, 'RETRY_DELAYS', (0.001, 0.001, 0.001))
        attempts = 0

        def handler(request):
            nonlocal attempts
            attempts += 1
            if attempts >= 3:
                return httpx.Response(200, content=b'X')
            return httpx.Response(500)

        async with make_client_for(handler) as client:
            dl = SegmentDownloader(client, ConnectivityMonitor(client))
            state, _ = await dl.download('https://x.test/seg_1.ts', tmp_path / 's.ts')
        assert state == 'done'
        assert attempts == 3


class TestPlaylistGaps:
    async def test_audio_media_without_uri_is_muxed(self):
        text = (
            '#EXTM3U\n'
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="g",NAME="deu"\n'  # kein URI
            '#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=640x360,AUDIO="g"\nv.m3u8\n'
        )

        async with make_client_for(lambda r: httpx.Response(200, text=text)) as c:
            master = await load_master(c, ConnectivityMonitor(c), 'https://x.test/m.m3u8')
        assert master.audios == []
        assert master.videos[0].kind == 'muxed'


class TestSchemaEdgeCases:
    def test_upward_jump_is_no_scheme(self):
        urls = [f'https://c.test/seg_{v}.ts' for v in (1, 2, 5, 6)]
        with pytest.raises(SchemaNotRecognized, match='klassifizierbar'):
            detect_template(make_media(urls, media_sequence=10))

    def test_inconsistent_wrap_moduli_rejected(self):
        # Rücksprünge um 3 und um 2 -> kein konsistenter Ring
        vals = [3, 1, 2, 3, 2, 3]
        urls = [f'https://c.test/seg_{v}.ts' for v in vals]
        with pytest.raises(SchemaNotRecognized):
            detect_template(make_media(urls, media_sequence=0))

    def test_ring_values_outside_modulus_rejected(self):
        # konsistente Sprünge (m=3), aber Wertebereich passt zu keinem Ring
        vals = [3, 4, 2, 3, 1, 2]
        urls = [f'https://c.test/seg_{v}.ts' for v in vals]
        with pytest.raises(SchemaNotRecognized):
            detect_template(make_media(urls, media_sequence=0))

    def test_zero_based_ring(self):
        vals = [((n + 3) % 5) for n in range(12)]
        urls = [f'https://c.test/static/seg_{v}.ts' for v in vals]
        media = make_media(urls, media_sequence=100)
        # Ring alleine (ohne monotone Nummer) reicht als Segmentnummer
        tpl = detect_template(media)
        assert tpl.url_for(112) == f'https://c.test/static/seg_{(112 + 3) % 5}.ts'

    def test_padding_mismatch_fails_validation(self):
        urls = [
            'https://c.test/seg_007.ts',
            'https://c.test/seg_08.ts',
            'https://c.test/seg_9.ts',
        ]
        with pytest.raises(SchemaNotRecognized, match='reproduziert'):
            detect_template(make_media(urls, media_sequence=7))

    def test_anchor_skips_segments_without_pdt(self):
        urls = [f'https://c.test/seg_{n}.ts' for n in range(20, 26)]
        media = make_media(urls, media_sequence=20)
        for seg in media.segments[:2]:
            seg.program_date_time = None
        tpl = detect_template(media)
        assert tpl.ref_n == 22  # erster Eintrag mit Zeitstempel

    def test_no_pdt_at_all(self):
        urls = [f'https://c.test/seg_{n}.ts' for n in range(20, 26)]
        media = make_media(urls, media_sequence=20, with_pdt=False)
        tpl = detect_template(media)
        assert tpl.ref_time is None
        assert tpl.time_for(21) is None

    def test_rotating_query_uses_latest(self):
        urls = [f'https://c.test/seg_{n}.ts?tok={n}' for n in range(30, 36)]
        tpl = detect_template(make_media(urls, media_sequence=30))
        assert tpl.query == 'tok=35'
        assert tpl.url_for(40).endswith('seg_40.ts?tok=35')

    def test_no_durations_defaults(self):
        urls = [f'https://c.test/seg_{n}.ts' for n in range(20, 26)]
        media = make_media(urls, media_sequence=20)
        for seg in media.segments:
            seg.duration = 0
        assert detect_template(media).seg_duration == 6.0


class TestProberScanExhausts:
    async def test_nothing_available_falls_back_to_known_good(self):
        prober = FakeProber(available=frozenset())
        result = await prober.find_oldest(10_000, max_lookback_s=4 * 1000)
        assert result.oldest_n == 10_000  # nichts gefunden -> bleibt beim Ausgangspunkt


class TestExtendProgress:
    async def test_on_progress_callback(self, cdn, client, monitor, store, cfg, channel):
        session = make_session_with_segments(store, channel, cdn, range(1005, 1010))
        calls = []
        await extend_back(
            session,
            store,
            client,
            monitor,
            cfg,
            seconds=8,
            on_progress=lambda kind, done, total: calls.append((kind, done, total)),
        )
        assert calls and calls[-1][1] == calls[-1][2]

    async def test_forward_without_anchor_skips_now_limit(
        self, cdn, client, monitor, store, cfg, channel
    ):
        session = make_session_with_segments(store, channel, cdn, range(1005, 1008), ref_time=None)
        results = await extend_forward(session, store, client, monitor, cfg, seconds=8)
        assert results['video'] == (2, 0)


class TestLiveRecorderInternals:
    async def test_sleep_or_stop_timeout_and_stop(self, cdn, client, monitor, store, cfg, channel):
        video = Rendition(kind='muxed', playlist_url=f'{cdn.BASE}/video-1080.m3u8')
        session = store.create(channel, 'x', cdn.master_url, video, None)
        recorder = LiveRecorder(session, store, client, monitor, cfg)
        await asyncio.wait_for(recorder._sleep_or_stop(0.01), timeout=1)  # Timeout-Pfad
        recorder.stop()
        await asyncio.wait_for(recorder._sleep_or_stop(60), timeout=1)  # Stop-Pfad

    async def test_deadline_task_cancelled_on_early_stop(
        self, cdn, client, monitor, store, cfg, channel, monkeypatch
    ):
        async def fast_sleep(self, seconds):
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=0.01)
            except TimeoutError:
                pass

        monkeypatch.setattr(LiveRecorder, '_sleep_or_stop', fast_sleep)
        video = Rendition(kind='muxed', playlist_url=f'{cdn.BASE}/video-1080.m3u8')
        session = store.create(
            channel,
            'x',
            cdn.master_url,
            video,
            None,
            target_start=cdn.seg_time(1009),
        )
        recorder = LiveRecorder(session, store, client, monitor, cfg)
        task = asyncio.create_task(recorder.run(duration_s=120))
        await asyncio.sleep(0.1)
        recorder.stop()
        await asyncio.wait_for(task, timeout=5)
        await asyncio.sleep(0)  # CancelledError im Deadline-Task verarbeiten
        assert session.status == 'complete'


class TestRankingGaps:
    def test_plain_substring_not_at_word_boundary(self):
        results = search_epg('essen', [entry('Delikatessen')])
        assert results and results[0].tier == 2

    def test_empty_query(self):
        assert search_epg('   ', [entry('Titel')]) == []


class TestGuardedWhileOffline:
    async def test_guarded_continues_without_backoff_when_offline(self):
        attempts = 0

        def handler(request):
            nonlocal attempts
            attempts += 1
            if request.url.path == '/probe':
                return httpx.Response(204)
            if attempts <= 2:
                raise httpx.ConnectError('down', request=request)
            return httpx.Response(200, text='ok')

        async with make_client_for(handler) as client:
            monitor = ConnectivityMonitor(client)
            monitor.FAIL_THRESHOLD = 1  # sofort offline -> kein Einzel-Backoff
            monitor.PROBE_INTERVAL_S = 0.01
            monitor.probe_url = 'https://x.test/probe'
            resp = await asyncio.wait_for(
                monitor.guarded(lambda: client.get('https://x.test/data')), timeout=3
            )
        assert resp.status_code == 200
