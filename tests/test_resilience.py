"""Tests für Netzausfall-Erkennung (ConnectivityMonitor) und Segment-Backfill."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import httpx

from mediathek_capture.config import AppConfig
from mediathek_capture.hls.playlist import MediaPlaylistInfo, SegmentInfo
from mediathek_capture.models import Channel, Rendition
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.probing.schema import detect_template
from mediathek_capture.recorder.live import LiveRecorder
from mediathek_capture.recorder.session import SessionStore

T0 = datetime(2026, 7, 3, 12, 0, 0, tzinfo=timezone.utc)


def make_media(first_n: int, count: int) -> MediaPlaylistInfo:
    segments = [
        SegmentInfo(
            url=f'https://cdn.example/live/seg_{first_n + i:08d}.ts',
            duration=4.0,
            program_date_time=T0 + timedelta(seconds=4 * (first_n + i)),
            discontinuity=False,
        )
        for i in range(count)
    ]
    return MediaPlaylistInfo(
        url='https://cdn.example/live/media.m3u8',
        target_duration=4.0,
        endlist=False,
        init_url=None,
        media_sequence=first_n,
        segments=segments,
    )


class TestConnectivityMonitor:
    async def test_goes_offline_after_threshold_and_recovers(self):
        probe_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal probe_calls
            probe_calls += 1
            # erste zwei Probes scheitern, dann ist das Netz wieder da
            if probe_calls <= 2:
                raise httpx.ConnectError('down', request=request)
            return httpx.Response(204)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monitor = ConnectivityMonitor(client)
        monitor.PROBE_INTERVAL_S = 0.01  # Test beschleunigen

        states: list[bool] = []
        monitor.on_state_change.append(states.append)

        for _ in range(ConnectivityMonitor.FAIL_THRESHOLD):
            monitor.report_failure()
        assert not monitor.is_online

        await asyncio.wait_for(monitor.wait_online(), timeout=2.0)
        assert monitor.is_online
        assert states == [False, True]
        await client.aclose()

    async def test_guarded_waits_and_retries(self):
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise httpx.ConnectTimeout('down', request=request)
            return httpx.Response(200, text='ok')

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monitor = ConnectivityMonitor(client)
        monitor.FAIL_THRESHOLD = 99  # Offline-Modus hier nicht triggern

        resp = await monitor.guarded(lambda: client.get('https://cdn.example/x'))
        assert resp.status_code == 200
        assert attempts == 3
        await client.aclose()


class TestBackfill:
    def test_gap_after_outage_is_backfilled_via_template(self, tmp_path: Path):
        """Rutschen Segmente während eines Ausfalls aus dem Playlist-Fenster,
        werden sie über das Namensschema direkt nachgeladen."""
        channel = Channel(id='test', name='Test', master_url='https://cdn.example/m.m3u8')
        store = SessionStore(tmp_path)
        video = Rendition(kind='video', playlist_url='https://cdn.example/live/media.m3u8')
        session = store.create(channel, 't', channel.master_url, video, None)

        recorder = LiveRecorder(
            session,
            store,
            client=cast('httpx.AsyncClient', None),  # kein HTTP in diesem Test
            monitor=cast('ConnectivityMonitor', None),
            cfg=AppConfig(),
        )

        # Erster Abruf: Fenster 100..109, Aufnahme beginnt am Live-Rand
        media1 = make_media(100, 10)
        session.created_at = T0 + timedelta(seconds=4 * 108)
        track = session.video
        assert track is not None
        track.template = detect_template(media1)
        segs = {}
        for ref in recorder._collect_new_segments(media1, track, segs):
            segs[ref.n] = ref
        assert min(segs) >= 107  # nur ab "jetzt", nicht das ganze Fenster

        # Netzausfall: nächster erfolgreicher Abruf zeigt Fenster 130..139 -
        # 108..129 fehlen teils im Fenster -> Backfill über Template
        media2 = make_media(130, 10)
        new = recorder._collect_new_segments(media2, track, segs)
        ns = sorted(ref.n for ref in new)
        expected_first = max(segs) + 1
        assert ns == list(range(expected_first, 140))
        # Backfill-URLs kommen aus dem Template
        gap_ref = next(r for r in new if r.n == 120)
        assert gap_ref.url == 'https://cdn.example/live/seg_00000120.ts'
        assert gap_ref.wall_time is not None
