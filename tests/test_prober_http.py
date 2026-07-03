"""Tests der HTTP-Pfade des Probers (HEAD/GET-Fallback, 403, 5xx) und
der Integration Schema-Erkennung -> Probing gegen das Fake-CDN."""

import pytest

from mediathek_capture.hls.playlist import load_media
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.probing.prober import Prober, TokenExpired
from mediathek_capture.probing.schema import detect_template

from .conftest import FakeCdn, make_client_for


async def make_prober(cdn, client, monitor, **kw) -> Prober:
    media = await load_media(client, monitor, f'{cdn.BASE}/video-1080.m3u8')
    tpl = detect_template(media)
    return Prober(tpl, client, monitor, min_interval_s=0.0, **kw)


class TestExists:
    async def test_head_true_false(self, cdn, client, monitor):
        cdn.oldest_available = 900
        prober = await make_prober(cdn, client, monitor)
        assert await prober.exists(1000) is True
        assert await prober.exists(899) is False
        assert prober.stats.requests == 2

    async def test_head_not_allowed_falls_back_to_range_get(self, cdn, client, monitor):
        cdn.head_status_override = 405
        prober = await make_prober(cdn, client, monitor)
        assert await prober.exists(1005) is True
        assert any(r.startswith('GET') for r in cdn.requests[-1:])

    async def test_many_forbidden_raise_token_expired(self, cdn, client, monitor):
        cdn.head_status_override = 403
        prober = await make_prober(cdn, client, monitor)
        for _ in range(10):
            assert await prober.exists(1005) is False
        with pytest.raises(TokenExpired):
            await prober.exists(1005)

    async def test_server_errors_return_unknown(self, cdn, client, monitor, monkeypatch):
        prober = await make_prober(cdn, client, monitor)
        cdn.head_status_override = 500

        async def no_sleep(_):
            pass

        monkeypatch.setattr('asyncio.sleep', no_sleep)
        assert await prober.exists(1005) is None

    async def test_throttle_enforces_spacing(self, cdn, client, monitor):
        media = await load_media(client, monitor, f'{cdn.BASE}/video-1080.m3u8')
        tpl = detect_template(media)
        prober = Prober(tpl, client, monitor, min_interval_s=0.01)
        import time

        start = time.monotonic()
        await prober.exists(1005)
        await prober.exists(1006)
        assert time.monotonic() - start >= 0.01

    async def test_window_skips_negative(self, cdn, client, monitor):
        cdn.oldest_available = 900  # alles unter 900 ist weg
        prober = await make_prober(cdn, client, monitor)
        # n=1: Fenster wäre -2..4 -> negative n werden gar nicht erst angefragt
        assert await prober.window_exists(1, k=3) is False
        seg_requests = [r for r in cdn.requests if 'seg_' in r]
        assert seg_requests  # es wurde geprobt ...
        assert all('-' not in r.split('seg_')[-1] for r in seg_requests)  # ... ohne negative n


class TestFindOldestHttp:
    async def test_full_probe_against_cdn(self, monitor):
        cdn = FakeCdn(window_start=1000, oldest_available=700)
        async with make_client_for(cdn.handler) as client:
            monitor = ConnectivityMonitor(client)
            prober = await make_prober(cdn, client, monitor)
            result = await prober.find_oldest(1000, max_lookback_s=4 * 5000)
        assert result.oldest_n == 700
        assert result.oldest_time == cdn.seg_time(700)
        assert result.lookback_s == (1000 - 700) * 4.0

    async def test_progress_callback_is_called(self, monitor):
        cdn = FakeCdn(window_start=1000, oldest_available=950)
        messages = []
        async with make_client_for(cdn.handler) as client:
            monitor = ConnectivityMonitor(client)
            media = await load_media(client, monitor, f'{cdn.BASE}/video-1080.m3u8')
            tpl = detect_template(media)
            prober = Prober(tpl, client, monitor, min_interval_s=0.0, on_progress=messages.append)
            await prober.find_oldest(1000, max_lookback_s=4 * 5000)
        assert any('binäre Suche' in m for m in messages)
