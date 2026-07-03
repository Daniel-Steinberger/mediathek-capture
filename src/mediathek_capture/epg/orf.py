"""EPG über die ORF-ON-API (api-tvthek.orf.at).

Auth: öffentlicher App-Key (HTTP Basic, aus dem ORF-ON-Client bekannt).
Der Schlüssel kann mit App-Versionen rotieren, bei 401 bitte aktualisieren.

Vergangene Tage + heute: /schedule/{datum}. Laufendes und kommendes Programm:
/livestreams (nur nahe Zukunft, weiter entfernte Tage liefert die API nicht).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from ..models import Channel, EpgEntry
from ..net import ConnectivityMonitor
from .base import EpgError, EpgProvider, fetch_json, register

log = logging.getLogger(__name__)

API = 'https://api-tvthek.orf.at/api/v4.3'
AUTH = ('orf_on_v43', 'jFRsbNPFiPSxuwnLbYDfCLUN5YNZ28mt')


class OrfEpgProvider(EpgProvider):
    name = 'orf'

    def __init__(self) -> None:
        self._channel_ids: dict[str, int] | None = None

    async def _channel_id_map(
        self, client: httpx.AsyncClient, monitor: ConnectivityMonitor
    ) -> dict[str, int]:
        """Mapping orf1/orf2/orf3/orfs -> numerische Channel-ID (aus /livestreams)."""
        if self._channel_ids is None:
            data = await self._get(client, monitor, f'{API}/livestreams')
            self._channel_ids = {
                key: val['id'] for key, val in data.items() if isinstance(val, dict) and 'id' in val
            }
        return self._channel_ids

    async def _get(self, client: httpx.AsyncClient, monitor: ConnectivityMonitor, url: str) -> Any:
        try:
            return await fetch_json(client, monitor, url, auth=AUTH)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401:
                raise EpgError(
                    'ORF-API: 401, der eingebaute App-Key ist vermutlich veraltet '
                    '(epg/orf.py: AUTH aktualisieren)'
                ) from e
            raise

    async def fetch_day(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        channel: Channel,
        day: date,
    ) -> list[EpgEntry]:
        key = channel.epg_channel_id or ''
        id_map = await self._channel_id_map(client, monitor)
        want_id = id_map.get(key)
        entries: dict[tuple, EpgEntry] = {}

        today = datetime.now().astimezone().date()
        if day <= today:
            data = await self._get(client, monitor, f'{API}/schedule/{day.isoformat()}')
            for item in data:
                if want_id is not None and item.get('main_channel_id') != want_id:
                    continue
                start_s = item.get('date')
                title = item.get('title') or item.get('headline')
                if not (start_s and title):
                    continue
                start = datetime.fromisoformat(start_s)
                end = start + timedelta(seconds=item.get('duration_seconds') or 0)
                e = EpgEntry(
                    provider=self.name,
                    channel_id=channel.id,
                    start=start,
                    end=end,
                    title=title,
                    subtitle=item.get('sub_headline'),
                    description=item.get('description'),
                )
                entries[(e.start, e.title)] = e

        # Laufend/kommend aus /livestreams ergänzen (deckt heute + nahe Zukunft)
        data = await self._get(client, monitor, f'{API}/livestreams')
        stream_list = data.get(key, {}).get('items', []) if isinstance(data, dict) else []
        for item in stream_list:
            start_s, end_s = item.get('start'), item.get('end')
            title = item.get('title') or item.get('headline')
            if not (start_s and end_s and title):
                continue
            start = datetime.fromisoformat(start_s)
            if start.date() != day:
                continue
            e = EpgEntry(
                provider=self.name,
                channel_id=channel.id,
                start=start,
                end=datetime.fromisoformat(end_s),
                title=title,
                subtitle=item.get('sub_headline'),
                description=item.get('description'),
            )
            entries.setdefault((e.start, e.title), e)

        return sorted(entries.values(), key=lambda e: e.start)


register(OrfEpgProvider())
