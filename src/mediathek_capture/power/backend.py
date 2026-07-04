"""Inhibit-Backends: logind (System-Bus, FD-basiert), systemd-inhibit als
Subprozess-Fallback und Session-PowerManagement (XFCE-Kompatibilität).

Alle Backends sind schmal und über das InhibitBackend-Protocol mockbar;
in Tests wird nie ein echter D-Bus angesprochen.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Coroutine, Mapping
from typing import Any, Protocol

from dbus_fast import BusType, Message, MessageType
from dbus_fast.aio import MessageBus

log = logging.getLogger(__name__)

APP_NAME = 'mediathek-capture'


class InhibitLock(Protocol):
    async def release(self) -> None: ...


class InhibitBackend(Protocol):
    name: str

    async def take(self, what: str, why: str) -> InhibitLock: ...


def detect_xfce(env: Mapping[str, str] | None = None) -> bool:
    """XFCE-Session erkennen (xfpm ignoriert logind-Block-Inhibitoren)."""
    env = os.environ if env is None else env
    return 'xfce' in env.get('XDG_CURRENT_DESKTOP', '').lower()


class FdLock:
    """logind-Inhibitor: lebt genau so lange, wie der Unix-FD offen ist."""

    def __init__(self, fd: int) -> None:
        self.fd = fd

    async def release(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class LogindBackend:
    """Inhibitoren über org.freedesktop.login1.Manager.Inhibit (System-Bus).

    mode='block' verhindert Suspend, mode='delay' verzögert ihn nur (für den
    WakeScheduler, der beim PrepareForSleep-Signal den RTC-Alarm setzt).
    """

    name = 'logind'
    MATCH_RULE = "type='signal',interface='org.freedesktop.login1.Manager',member='PrepareForSleep'"

    def __init__(self, mode: str = 'block') -> None:
        self.mode = mode
        self._bus: MessageBus | None = None
        self._sleep_callbacks: list[Callable[[bool], Coroutine[Any, Any, None]]] = []
        self._signal_tasks: set[asyncio.Task[None]] = set()

    async def _ensure_bus(self) -> MessageBus:
        if self._bus is None:
            self._bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()
        return self._bus

    async def take(self, what: str, why: str) -> FdLock:
        bus = await self._ensure_bus()
        reply = await bus.call(
            Message(
                destination='org.freedesktop.login1',
                path='/org/freedesktop/login1',
                interface='org.freedesktop.login1.Manager',
                member='Inhibit',
                signature='ssss',
                body=[what, APP_NAME, why, self.mode],
            )
        )
        if reply is None or reply.message_type == MessageType.ERROR:
            raise RuntimeError(f'logind Inhibit fehlgeschlagen: {reply.body if reply else "?"}')
        return FdLock(reply.unix_fds[reply.body[0]])

    async def subscribe_prepare_for_sleep(
        self, cb: Callable[[bool], Coroutine[Any, Any, None]]
    ) -> None:
        """PrepareForSleep abonnieren; cb(True)=Suspend beginnt, cb(False)=Resume."""
        bus = await self._ensure_bus()
        self._sleep_callbacks.append(cb)
        if len(self._sleep_callbacks) == 1:
            await bus.call(
                Message(
                    destination='org.freedesktop.DBus',
                    path='/org/freedesktop/DBus',
                    interface='org.freedesktop.DBus',
                    member='AddMatch',
                    signature='s',
                    body=[self.MATCH_RULE],
                )
            )
            bus.add_message_handler(self._on_message)

    def _on_message(self, msg: Message) -> None:
        if (
            msg.message_type == MessageType.SIGNAL
            and msg.interface == 'org.freedesktop.login1.Manager'
            and msg.member == 'PrepareForSleep'
        ):
            going_down = bool(msg.body[0])
            for cb in self._sleep_callbacks:
                task = asyncio.get_running_loop().create_task(cb(going_down))
                self._signal_tasks.add(task)
                task.add_done_callback(self._signal_tasks.discard)


class ProcLock:
    """Hält ein systemd-inhibit-Kind; release beendet es."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc

    async def release(self) -> None:
        if self.proc.returncode is None:
            self.proc.terminate()
        await self.proc.wait()


class SubprocessInhibitBackend:
    """Fallback ohne D-Bus-Verbindung: systemd-inhibit als Kindprozess."""

    name = 'systemd-inhibit'

    async def take(self, what: str, why: str) -> ProcLock:
        proc = await asyncio.create_subprocess_exec(
            'systemd-inhibit',
            f'--what={what}',
            f'--who={APP_NAME}',
            f'--why={why}',
            '--mode=block',
            'sleep',
            'infinity',
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return ProcLock(proc)


class CookieLock:
    def __init__(self, backend: SessionPmBackend, cookie: int) -> None:
        self.backend = backend
        self.cookie = cookie

    async def release(self) -> None:
        await self.backend.uninhibit(self.cookie)


class SessionPmBackend:
    """org.freedesktop.PowerManagement auf dem Session-Bus.

    Wird von xfpm respektiert; nötig, weil XFCE bis 4.18 als selber User
    suspendiert und logind-Block-Inhibitoren dabei umgangen werden
    (systemd < 257, siehe docs/erkenntnisse.md).
    """

    name = 'session-pm'
    DEST = 'org.freedesktop.PowerManagement'
    PATH = '/org/freedesktop/PowerManagement/Inhibit'
    IFACE = 'org.freedesktop.PowerManagement.Inhibit'

    def __init__(self) -> None:
        self._bus: MessageBus | None = None

    async def _ensure_bus(self) -> MessageBus:
        if self._bus is None:
            self._bus = await MessageBus(bus_type=BusType.SESSION).connect()
        return self._bus

    async def take(self, what: str, why: str) -> CookieLock:
        # 'what' ist hier bedeutungslos: die Session-PM-API kennt nur ein
        # pauschales Inhibit (unterdrückt bei xfpm u.U. auch Lock/DPMS)
        bus = await self._ensure_bus()
        reply = await bus.call(
            Message(
                destination=self.DEST,
                path=self.PATH,
                interface=self.IFACE,
                member='Inhibit',
                signature='ss',
                body=[APP_NAME, why],
            )
        )
        if reply is None or reply.message_type == MessageType.ERROR:
            raise RuntimeError(f'Session-PM Inhibit fehlgeschlagen: {reply.body if reply else "?"}')
        return CookieLock(self, reply.body[0])

    async def uninhibit(self, cookie: int) -> None:
        bus = await self._ensure_bus()
        await bus.call(
            Message(
                destination=self.DEST,
                path=self.PATH,
                interface=self.IFACE,
                member='UnInhibit',
                signature='u',
                body=[cookie],
            )
        )
