"""Zentraler HTTP-Client mit kurzen Timeouts und Offline-Erkennung.

Netzwerkunterbrechungen sollen schnell bemerkt werden (kurze Timeouts) und
laufende Vorgänge pausieren statt abzubrechen: Der ConnectivityMonitor
wechselt nach mehreren aufeinanderfolgenden Verbindungsfehlern in den
Offline-Zustand, probt periodisch (mit Backoff), und weckt Wartende über
``wait_online()``, sobald die Verbindung wieder steht.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx

log = logging.getLogger(__name__)

T = TypeVar('T')

USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) mediathek-capture/0.1'

# Fehler, die auf ein Netzwerkproblem (statt eine Server-Antwort) hindeuten
CONNECTIVITY_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.ReadError,
    httpx.RemoteProtocolError,
    httpx.PoolTimeout,
)


def make_client(connect_timeout: float = 5.0, read_timeout: float = 10.0) -> httpx.AsyncClient:
    timeout = httpx.Timeout(connect=connect_timeout, read=read_timeout, write=10.0, pool=5.0)
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
        headers={'User-Agent': USER_AGENT},
        limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
    )


class ConnectivityMonitor:
    """Erkennt Netzausfälle und meldet, wenn die Verbindung wieder steht."""

    FAIL_THRESHOLD = 3
    PROBE_INTERVAL_S = 5.0
    PROBE_MAX_INTERVAL_S = 30.0
    DEFAULT_PROBE_URL = 'https://connectivitycheck.gstatic.com/generate_204'

    def __init__(self, client: httpx.AsyncClient, probe_url: str | None = None) -> None:
        self._client = client
        self.probe_url = probe_url or self.DEFAULT_PROBE_URL
        self._consecutive_failures = 0
        self._online = asyncio.Event()
        self._online.set()
        self._probe_task: asyncio.Task | None = None
        self.on_state_change: list[Callable[[bool], None]] = []

    @property
    def is_online(self) -> bool:
        return self._online.is_set()

    def _set_state(self, online: bool) -> None:
        if online == self.is_online:
            return
        if online:
            log.info('Netzwerk wieder verfügbar, setze fort')
            self._online.set()
        else:
            log.warning('Netzwerk offline, pausiere und probe periodisch')
            self._online.clear()
        for cb in self.on_state_change:
            try:
                cb(online)
            except Exception:
                log.exception('on_state_change-Callback fehlgeschlagen')

    def report_success(self) -> None:
        self._consecutive_failures = 0
        self._set_state(True)

    def report_failure(self) -> None:
        """Von Aufrufern bei CONNECTIVITY_ERRORS zu melden."""
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.FAIL_THRESHOLD and self.is_online:
            self._set_state(False)
            self._probe_task = asyncio.create_task(self._probe_loop())

    async def wait_online(self) -> None:
        await self._online.wait()

    async def _probe_loop(self) -> None:
        interval = self.PROBE_INTERVAL_S
        while not self.is_online:
            try:
                await self._client.head(self.probe_url)
            except httpx.HTTPError:
                await asyncio.sleep(interval)
                interval = min(interval * 1.5, self.PROBE_MAX_INTERVAL_S)
                continue
            self.report_success()

    async def guarded(self, coro_factory: Callable[[], Awaitable[T]]) -> T:
        """Führt einen Request aus; bei Netzfehlern wird gemeldet und auf
        Wiederverbindung gewartet, dann erneut versucht (bis Erfolg oder
        Nicht-Netzwerk-Fehler)."""
        while True:
            await self.wait_online()
            try:
                result = await coro_factory()
            except CONNECTIVITY_ERRORS:
                self.report_failure()
                if self.is_online:
                    # Schwelle noch nicht erreicht: kurzer Backoff, dann retry
                    await asyncio.sleep(1.0)
                continue
            self.report_success()
            return result


async def fetch_text(client: httpx.AsyncClient, monitor: ConnectivityMonitor, url: str) -> str:
    """Text-Ressource laden, netzausfalltolerant; HTTP-Fehler werfen."""
    resp = await monitor.guarded(lambda: client.get(url))
    resp.raise_for_status()
    return resp.text
