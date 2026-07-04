"""WakeScheduler: System darf schlafen, wacht aber per RTC-Alarm rechtzeitig
vor dem nächsten Timer auf (power_mode='sleep_wake').

Muster (MythTV-Praxis): dauerhafter delay:sleep-Inhibitor + PrepareForSleep-
Abo. Beim Suspend (True) wird der Alarm über das konfigurierbare Kommando
(Default: sudo -n rtcwake -m no -t <epoch>) gesetzt und der Delay-Lock
freigegeben; beim Resume (False) wird der Lock neu genommen und die
on_resume-Callbacks feuern (Timer sofort neu evaluieren).
"""

from __future__ import annotations

import asyncio
import logging
import shlex
from collections.abc import Awaitable, Callable

from .backend import InhibitLock, LogindBackend

log = logging.getLogger(__name__)

WHY = 'RTC-Alarm vor dem Suspend setzen'


def probe_command(template: str) -> list[str]:
    """Aus dem Alarm-Template das Probe-Kommando ableiten (Binary --version)."""
    cmd: list[str] = []
    for tok in shlex.split(template):
        cmd.append(tok)
        if tok not in ('sudo', '-n'):
            break  # das eigentliche Binary ist erreicht
    return [*cmd, '--version']


async def probe_wake_command(template: str) -> bool:
    """Prüft, ob das Aufwach-Kommando ohne Passwort lauffähig ist."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *probe_command(template),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        rc = await proc.wait()
    except OSError as e:
        log.info('Aufwach-Probe fehlgeschlagen: %s', e)
        return False
    return rc == 0


class WakeScheduler:
    def __init__(
        self,
        backend: LogindBackend,
        next_wake_epoch: Callable[[], int | None],
        command_template: str,
    ) -> None:
        if backend.mode != 'delay':
            raise ValueError('WakeScheduler braucht ein LogindBackend im delay-Modus')
        self._backend = backend
        self.next_wake_epoch = next_wake_epoch
        self._template = command_template
        self._delay_lock: InhibitLock | None = None
        self.on_resume: list[Callable[[], Awaitable[None]]] = []
        self.wake_ok: bool | None = None  # letztes probe()-Ergebnis

    async def start(self) -> None:
        self._delay_lock = await self._backend.take('sleep', WHY)
        await self._backend.subscribe_prepare_for_sleep(self._on_prepare_for_sleep)

    async def stop(self) -> None:
        if self._delay_lock is not None:
            await self._delay_lock.release()
            self._delay_lock = None

    async def probe(self) -> bool:
        self.wake_ok = await probe_wake_command(self._template)
        return self.wake_ok

    async def _on_prepare_for_sleep(self, going_down: bool) -> None:
        if going_down:
            epoch = self.next_wake_epoch()
            if epoch is None:
                log.info('Suspend ohne anstehenden Timer, kein RTC-Alarm nötig')
            else:
                await self._set_alarm(epoch)
            # Delay-Budget (InhibitDelayMaxSec) freigeben, Suspend läuft weiter
            await self.stop()
        else:
            if self._delay_lock is None:
                self._delay_lock = await self._backend.take('sleep', WHY)
            log.info('System-Resume, Timer werden neu evaluiert')
            for cb in self.on_resume:
                await cb()

    async def _set_alarm(self, epoch: int) -> None:
        cmd = shlex.split(self._template.format(epoch=epoch))
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err = await proc.communicate()
        except OSError:
            log.exception('RTC-Alarm-Kommando nicht startbar')
            return
        if proc.returncode != 0:
            log.error(
                'RTC-Alarm fehlgeschlagen (rc=%s): %s',
                proc.returncode,
                err.decode(errors='replace').strip(),
            )
        else:
            log.info('RTC-Alarm gesetzt (Epoch %d)', epoch)
