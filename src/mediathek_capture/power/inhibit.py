"""SleepInhibitor: hält Suspend-Locks, solange Gründe registriert sind.

Referenzzählung über benannte Gründe (z.B. 'recording:<id>', 'timer-pending');
beim Übergang 0 -> >0 werden die konfigurierten Locks genommen, bei >0 -> 0
freigegeben. Fehler einzelner Backends werden geloggt, nie propagiert.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Sequence

from .backend import InhibitBackend, InhibitLock

log = logging.getLogger(__name__)

WHY = 'Aufnahme läuft oder Timer stehen an'


class SleepInhibitor:
    def __init__(
        self,
        chain: Sequence[InhibitBackend],
        session_backend: InhibitBackend | None = None,
        inhibit_lid: bool = False,
    ) -> None:
        self._chain = chain
        self._session_backend = session_backend
        self._inhibit_lid = inhibit_lid
        self._reasons: set[str] = set()
        self._locks: list[InhibitLock] = []
        self._mutex = asyncio.Lock()
        self.backends_ok = True

    @property
    def active(self) -> bool:
        """True, wenn derzeit mindestens ein Lock gehalten wird."""
        return bool(self._locks)

    @property
    def reasons(self) -> set[str]:
        return set(self._reasons)

    @property
    def uses_session_pm(self) -> bool:
        return self._session_backend is not None

    async def add(self, reason: str) -> None:
        async with self._mutex:
            self._reasons.add(reason)
            if not self._locks:
                await self._acquire()

    async def remove(self, reason: str) -> None:
        async with self._mutex:
            self._reasons.discard(reason)
            if not self._reasons and self._locks:
                await self._release_all()

    @contextlib.asynccontextmanager
    async def hold(self, reason: str) -> AsyncIterator[None]:
        await self.add(reason)
        try:
            yield
        finally:
            await self.remove(reason)

    async def clear(self) -> None:
        """Alle Gründe verwerfen und Locks freigeben (Shutdown)."""
        async with self._mutex:
            self._reasons.clear()
            await self._release_all()

    async def _acquire(self) -> None:
        ok = True
        whats = ['sleep'] + (['handle-lid-switch'] if self._inhibit_lid else [])
        for what in whats:
            lock = await self._take_chain(what)
            if lock is None:
                ok = False
            else:
                self._locks.append(lock)
        if self._session_backend is not None:
            try:
                self._locks.append(await self._session_backend.take('sleep', WHY))
            except Exception:
                ok = False
                log.warning('Session-PM-Inhibit fehlgeschlagen', exc_info=True)
        self.backends_ok = ok

    async def _take_chain(self, what: str) -> InhibitLock | None:
        for backend in self._chain:
            try:
                return await backend.take(what, WHY)
            except Exception:
                log.warning(
                    'Inhibit (%s) über %s fehlgeschlagen', what, backend.name, exc_info=True
                )
        return None

    async def _release_all(self) -> None:
        locks, self._locks = self._locks, []
        for lock in locks:
            try:
                await lock.release()
            except Exception:
                log.warning('Inhibit-Freigabe fehlgeschlagen', exc_info=True)
