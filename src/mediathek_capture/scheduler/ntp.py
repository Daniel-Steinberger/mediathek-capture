"""Systemzeit-Prüfung via NTP.

Timer-Aufnahmen hängen an der Systemuhr. Vor/geht die Uhr falsch, würde die
Aufnahme den Anfang verpassen. Der Offset (NTP-Zeit - Systemzeit) wird
periodisch gemessen, bei der Timer-Berechnung berücksichtigt und in der
Oberfläche als Warnung angezeigt, wenn er zu groß ist.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import ntplib

log = logging.getLogger(__name__)

RECHECK_INTERVAL_S = 3600.0


@dataclass
class NtpStatus:
    offset_s: float | None  # NTP - System; None = Messung fehlgeschlagen
    checked_at: float | None
    error: str | None = None

    def is_warning(self, threshold_s: float) -> bool:
        return self.offset_s is not None and abs(self.offset_s) > threshold_s


class NtpChecker:
    def __init__(self, server: str = 'pool.ntp.org', timeout_s: float = 3.0) -> None:
        self.server = server
        self.timeout_s = timeout_s
        self.status = NtpStatus(offset_s=None, checked_at=None)

    def _query_sync(self) -> float:
        client = ntplib.NTPClient()
        response = client.request(self.server, version=3, timeout=self.timeout_s)
        return response.offset

    async def check(self) -> NtpStatus:
        """Misst den Offset (blockierendes UDP im Executor)."""
        try:
            offset = await asyncio.get_running_loop().run_in_executor(None, self._query_sync)
            self.status = NtpStatus(offset_s=offset, checked_at=time.time())
            log.info('NTP-Offset zu %s: %+.3f s', self.server, offset)
        except Exception as e:
            # NTP kann gefiltert sein (UDP 123), Timer laufen trotzdem
            self.status = NtpStatus(offset_s=None, checked_at=time.time(), error=str(e))
            log.warning('NTP-Prüfung fehlgeschlagen (%s), Timer nutzt Systemzeit', e)
        return self.status

    async def ensure_fresh(self) -> NtpStatus:
        if self.status.checked_at is None or (
            time.time() - self.status.checked_at > RECHECK_INTERVAL_S
        ):
            await self.check()
        return self.status

    @property
    def offset_s(self) -> float:
        """Anzuwendender Offset (0, wenn unbekannt)."""
        return self.status.offset_s or 0.0
