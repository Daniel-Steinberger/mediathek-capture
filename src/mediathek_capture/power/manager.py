"""PowerManager: bündelt SleepInhibitor und WakeScheduler nach power_mode.

Logik: eine laufende Aufnahme hält immer wach (auch bei sleep_wake);
anstehende Timer halten bei 'inhibit' wach, bei 'sleep_wake' übernimmt
stattdessen der WakeScheduler (RTC-Alarm). 'off' schaltet alles ab.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime

from ..config import AppConfig
from .backend import (
    InhibitBackend,
    LogindBackend,
    SessionPmBackend,
    SubprocessInhibitBackend,
    detect_xfce,
)
from .inhibit import SleepInhibitor
from .wake import WakeScheduler

log = logging.getLogger(__name__)


@dataclass
class PowerStatus:
    mode: str
    active: bool  # Suspend derzeit blockiert
    reasons: list[str]
    backends_ok: bool
    xfce_compat: bool
    wake_ok: bool | None  # None = nicht geprüft bzw. nicht relevant


class PowerManager:
    def __init__(
        self,
        cfg: AppConfig,
        inhibitor: SleepInhibitor,
        wake: WakeScheduler | None = None,
    ) -> None:
        self.cfg = cfg
        self.inhibitor = inhibitor
        self.wake = wake
        self.on_resume: list[Callable[[], Awaitable[None]]] = []
        self.on_status_changed: list[Callable[[], None]] = []
        self._next_rec_start: datetime | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        if wake is not None:
            wake.next_wake_epoch = self.next_wake_epoch
            wake.on_resume.append(self._resumed)

    # --- Lebenszyklus ---

    async def start(self) -> None:
        """Ausstehende Lock-Wechsel abschließen; bei sleep_wake zusätzlich
        Delay-Lock nehmen, Signal abonnieren und Aufwach-Probe ausführen."""
        for task in list(self._tasks):
            await task
        if self.wake is not None:
            await self.wake.start()
            await self.wake.probe()
        self._notify_status()

    async def aclose(self) -> None:
        """Ausstehende Lock-Wechsel abschließen, alles freigeben."""
        for task in list(self._tasks):
            await task
        if self.wake is not None:
            await self.wake.stop()
        await self.inhibitor.clear()

    # --- Ereignisse (sync aufrufbar, Lock-Wechsel laufen als Task) ---

    def recording_started(self, session_id: str) -> None:
        if self.cfg.power_mode == 'off':
            return
        self._schedule(self.inhibitor.add(f'recording:{session_id}'))

    def recording_stopped(self, session_id: str) -> None:
        if self.cfg.power_mode == 'off':
            return
        self._schedule(self.inhibitor.remove(f'recording:{session_id}'))

    def timers_changed(self, next_rec_start: datetime | None) -> None:
        """Nächster Aufnahmebeginn (inkl. Vorlauf) oder None ohne Timer."""
        self._next_rec_start = next_rec_start
        if self.cfg.power_mode != 'inhibit':
            return  # sleep_wake liest _next_rec_start beim Suspend; off: nichts
        if next_rec_start is not None:
            self._schedule(self.inhibitor.add('timer-pending'))
        else:
            self._schedule(self.inhibitor.remove('timer-pending'))

    def next_wake_epoch(self) -> int | None:
        """Aufwachzeitpunkt: nächster Aufnahmebeginn minus Vorlauf."""
        if self._next_rec_start is None:
            return None
        return int(self._next_rec_start.timestamp()) - self.cfg.power_wake_lead_s

    # --- Status ---

    def status(self) -> PowerStatus:
        return PowerStatus(
            mode=self.cfg.power_mode,
            active=self.inhibitor.active,
            reasons=sorted(self.inhibitor.reasons),
            backends_ok=self.inhibitor.backends_ok,
            xfce_compat=self.inhibitor.uses_session_pm,
            wake_ok=self.wake.wake_ok if self.wake else None,
        )

    def summary(self) -> str:
        """Kurztext für Statusbar und CLI."""
        st = self.status()
        if st.mode == 'off':
            return 'Energieverwaltung: aus'
        parts: list[str] = []
        if st.active:
            n = len(st.reasons)
            parts.append(f'⏻ wachgehalten ({n} {"Grund" if n == 1 else "Gründe"})')
        elif st.mode == 'inhibit':
            parts.append('Suspend erlaubt')
        if not st.backends_ok:
            parts.append('Inhibit-Backends gestört')
        if st.mode == 'sleep_wake':
            if st.wake_ok is None:
                parts.append('Aufwachen: ungeprüft')
            elif st.wake_ok:
                parts.append('Aufwachen: eingerichtet')
            else:
                parts.append('Aufwachen: nicht eingerichtet')
        return ', '.join(parts)

    # --- intern ---

    async def _resumed(self) -> None:
        for cb in self.on_resume:
            await cb()
        self._notify_status()

    def _schedule(self, coro: Coroutine[object, object, None]) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            log.debug('Kein laufender Event-Loop, Energie-Aktion verworfen')
            return
        task = loop.create_task(self._guarded(coro))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _guarded(self, coro: Coroutine[object, object, None]) -> None:
        try:
            await coro
        except Exception:
            log.exception('Energie-Aktion fehlgeschlagen')
        self._notify_status()

    def _notify_status(self) -> None:
        for cb in self.on_status_changed:
            cb()


def create_power_manager(cfg: AppConfig) -> PowerManager:
    """Backends nach Konfiguration zusammenstecken."""
    chain: list[InhibitBackend] = [LogindBackend(), SubprocessInhibitBackend()]
    use_xfce = cfg.power_xfce_compat == 'on' or (cfg.power_xfce_compat == 'auto' and detect_xfce())
    session = SessionPmBackend() if use_xfce else None
    inhibitor = SleepInhibitor(chain, session, inhibit_lid=cfg.power_inhibit_lid)
    wake: WakeScheduler | None = None
    if cfg.power_mode == 'sleep_wake':
        wake = WakeScheduler(LogindBackend(mode='delay'), lambda: None, cfg.power_wake_command)
    return PowerManager(cfg, inhibitor, wake)
