"""Rückwärts-Probing: Wie weit reichen Segmente eines Livestreams zurück?

Live-Playlists zeigen nur ein kurzes Fenster (oft < 2 h). Die Segmente
liegen aber meist deutlich länger auf dem CDN. Über das erkannte
SegmentTemplate wird per HEAD/Range-Requests geprüft, welche Nummern noch
existieren: erst exponentielles Bracketing rückwärts, dann binäre Suche,
zum Schluss lineare Feinabtastung. Einzelne Lücken werden über ein
Verifikationsfenster (n±k) toleriert.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import httpx

from ..models import SegmentTemplate
from ..net import CONNECTIVITY_ERRORS, ConnectivityMonitor

log = logging.getLogger(__name__)


class TokenExpired(Exception):
    """Viele 403, vermutlich ist das URL-Token abgelaufen."""


@dataclass
class ProbeStats:
    requests: int = 0
    forbidden: int = 0


@dataclass
class ProbeResult:
    oldest_n: int
    oldest_time: datetime | None
    newest_checked_n: int
    lookback_s: float
    stats: ProbeStats = field(default_factory=ProbeStats)


class Prober:
    def __init__(
        self,
        template: SegmentTemplate,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        concurrency: int = 4,
        min_interval_s: float = 0.05,
        window_k: int = 3,
        on_progress: Callable[[str], None] | None = None,
    ):
        self.template = template
        self._client = client
        self._monitor = monitor
        self._sem = asyncio.Semaphore(concurrency)
        self._min_interval_s = min_interval_s
        self._last_request = 0.0
        self._rate_lock = asyncio.Lock()
        self.window_k = window_k
        self.stats = ProbeStats()
        self._on_progress = on_progress or (lambda msg: None)

    async def _throttle(self) -> None:
        async with self._rate_lock:
            now = asyncio.get_running_loop().time()
            wait = self._last_request + self._min_interval_s - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = asyncio.get_running_loop().time()

    async def exists(self, n: int) -> bool | None:
        """True/False, oder None wenn nicht feststellbar (Serverfehler)."""
        url = self.template.url_for(n)
        async with self._sem:
            for attempt in range(3):
                await self._throttle()
                try:
                    resp = await self._monitor.guarded(lambda: self._client.head(url))
                    if resp.status_code in (405, 501):
                        resp = await self._monitor.guarded(
                            lambda: self._client.get(url, headers={'Range': 'bytes=0-1'})
                        )
                except CONNECTIVITY_ERRORS:  # guarded gibt bei Dauerausfall weiter
                    continue
                self.stats.requests += 1
                if resp.status_code in (200, 206):
                    return True
                if resp.status_code in (404, 410):
                    return False
                if resp.status_code == 403:
                    self.stats.forbidden += 1
                    if self.stats.forbidden > 10:
                        raise TokenExpired(url)
                    return False
                await asyncio.sleep(0.5 * (attempt + 1))
            return None

    async def window_exists(self, n: int, k: int | None = None) -> bool:
        """Verfügbar, wenn irgendein Segment in n±k existiert (Lücken-Toleranz)."""
        k = self.window_k if k is None else k
        ns = [m for m in range(n - k, n + k + 1) if m >= 0]
        results = await asyncio.gather(*(self.exists(m) for m in ns))
        return any(r is True for r in results)

    async def find_oldest(self, known_good_n: int, max_lookback_s: float) -> ProbeResult:
        """Findet die älteste noch abrufbare Segmentnummer <= known_good_n."""
        seg_dur = self.template.seg_duration
        max_back = max(1, int(max_lookback_s / seg_dur))
        floor_n = max(0, known_good_n - max_back)

        # Phase A: exponentielles Bracketing rückwärts (Start: ~5 Minuten)
        step = max(1, int(300 / seg_dur))
        good = known_good_n
        bad: int | None = None
        while True:
            cand = known_good_n - step
            if cand <= floor_n:
                if await self.window_exists(floor_n):
                    good = floor_n
                    self._on_progress(f'Lookback-Limit erreicht (n={floor_n})')
                else:
                    bad = floor_n
                break
            if await self.window_exists(cand):
                good = cand
                step *= 2
                self._on_progress(f'verfügbar bei n={cand}, verdopple Schrittweite')
            else:
                bad = cand
                self._on_progress(f'nicht mehr verfügbar bei n={cand}, starte binäre Suche')
                break

        # Phase B: binäre Suche auf der Grenze bad (weg) < good (da)
        if bad is not None:
            while good - bad > 1:
                mid = (good + bad) // 2
                if await self.window_exists(mid):
                    good = mid
                else:
                    bad = mid
                self._on_progress(f'binäre Suche: [{bad}, {good}]')

        # Phase C: lineare Feinabtastung, kleinstes n, das wirklich existiert.
        # Bei erreichtem Lookback-Limit (bad is None) nicht darunter suchen.
        scan_start = good if bad is None else max(0, good - self.window_k)
        oldest = good
        for n in range(scan_start, good + self.window_k + 1):
            if await self.exists(n) is True:
                oldest = n
                break

        oldest_time = self.template.time_for(oldest)
        lookback = (known_good_n - oldest) * seg_dur
        log.info(
            'Ältestes verfügbares Segment: n=%d (%s), %.0f min zurück, %d Requests',
            oldest,
            oldest_time,
            lookback / 60,
            self.stats.requests,
        )
        return ProbeResult(
            oldest_n=oldest,
            oldest_time=oldest_time,
            newest_checked_n=known_good_n,
            lookback_s=lookback,
            stats=self.stats,
        )
