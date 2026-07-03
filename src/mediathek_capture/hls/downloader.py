"""Paralleler Segment-Downloader mit Retry und Offline-Toleranz."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx

from ..net import ConnectivityMonitor

log = logging.getLogger(__name__)

RETRY_DELAYS = (0.5, 2.0, 8.0)

# Ergebniszustände: "done" | "missing" (404/410) | "forbidden" (403, Token?)
#                   | "error" (wiederholte 5xx/Serverfehler)


class SegmentDownloader:
    def __init__(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        per_host: int = 6,
    ) -> None:
        self._client = client
        self._monitor = monitor
        self._sem = asyncio.Semaphore(per_host)

    async def download(self, url: str, dest: Path) -> tuple[str, int]:
        """Lädt ein Segment nach ``dest``. Gibt (state, size) zurück.

        Bei Netzausfall wird gewartet (ConnectivityMonitor) und fortgesetzt -
        der Aufruf schlägt dadurch nicht fehl, er dauert nur länger.
        """
        if dest.exists() and dest.stat().st_size > 0:
            return ('done', dest.stat().st_size)

        async with self._sem:
            last_state = 'error'
            for attempt, delay in enumerate((0.0, *RETRY_DELAYS)):
                if delay:
                    await asyncio.sleep(delay)
                resp = await self._monitor.guarded(lambda: self._client.get(url))
                if resp.status_code == 200 and resp.content:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dest.with_suffix(dest.suffix + '.tmp')
                    tmp.write_bytes(resp.content)
                    tmp.replace(dest)
                    return ('done', len(resp.content))
                if resp.status_code in (404, 410):
                    return ('missing', 0)
                if resp.status_code == 403:
                    return ('forbidden', 0)
                log.debug('Segment %s: HTTP %s (Versuch %d)', url, resp.status_code, attempt + 1)
                last_state = 'error'
            return (last_state, 0)
