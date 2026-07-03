"""Tests des Rückwärts-Probings (binäre Suche mit Lücken-Toleranz)."""

from datetime import datetime, timezone
from typing import cast

import httpx

from mediathek_capture.models import SegmentTemplate, UrlField
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.probing.prober import Prober


def make_template() -> SegmentTemplate:
    return SegmentTemplate(
        template='https://cdn.example/seg_{0}.ts',
        fields=[UrlField(kind='affine', width=1, base=0)],
        seg_duration=4.0,
        ref_n=10_000,
        ref_time=datetime(2026, 7, 3, 12, 0, 0, tzinfo=timezone.utc),
        media_playlist_url='https://cdn.example/media.m3u8',
    )


class FakeProber(Prober):
    """Prober mit simulierter CDN-Verfügbarkeit statt HTTP."""

    def __init__(self, available, gaps=frozenset(), **kw):
        super().__init__(
            make_template(),
            client=cast('httpx.AsyncClient', None),  # HTTP wird durch exists() ersetzt
            monitor=cast('ConnectivityMonitor', None),
            min_interval_s=0.0,
            **kw,
        )
        self._available = available  # range der existierenden n
        self._gaps = gaps

    async def exists(self, n: int) -> bool | None:
        self.stats.requests += 1
        return n in self._available and n not in self._gaps


async def test_finds_exact_oldest():
    prober = FakeProber(available=range(8_000, 10_001))
    result = await prober.find_oldest(10_000, max_lookback_s=4 * 10_000)
    assert result.oldest_n == 8_000


async def test_tolerates_single_gaps():
    # Lücken im verfügbaren Bereich dürfen die Suche nicht früh abbrechen
    gaps = {9_500, 9_100, 8_800, 8_300}
    prober = FakeProber(available=range(8_000, 10_001), gaps=gaps)
    result = await prober.find_oldest(10_000, max_lookback_s=4 * 10_000)
    assert result.oldest_n <= 8_005  # nahe der echten Grenze

    # deutlich effizienter als lineares Absuchen
    assert result.stats.requests < 500


async def test_everything_available_hits_lookback_limit():
    prober = FakeProber(available=range(0, 10_001))
    result = await prober.find_oldest(10_000, max_lookback_s=4 * 1_000)
    assert result.oldest_n == 9_000


async def test_nothing_beyond_playlist():
    prober = FakeProber(available=range(10_000, 10_001))
    result = await prober.find_oldest(10_000, max_lookback_s=4 * 10_000)
    # nichts älteres verfügbar -> bleibt (nahe) bei known_good
    assert result.oldest_n >= 9_997


async def test_time_mapping_of_result():
    prober = FakeProber(available=range(9_100, 10_001))
    result = await prober.find_oldest(10_000, max_lookback_s=4 * 10_000)
    assert result.oldest_time is not None
    delta_s = (10_000 - result.oldest_n) * 4.0
    assert abs(result.lookback_s - delta_s) < 0.01
