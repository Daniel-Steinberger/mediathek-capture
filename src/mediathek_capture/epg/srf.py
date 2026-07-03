"""EPG über den öffentlichen SRG-SSR Integration Layer (il.srgssr.ch)."""

from __future__ import annotations

import logging
from datetime import date, datetime

import httpx

from ..models import Channel, EpgEntry
from ..net import ConnectivityMonitor
from .base import EpgProvider, fetch_json, register

log = logging.getLogger(__name__)

API = 'https://il.srgssr.ch/integrationlayer/2.0/srf/programGuide/tv/byDate'


class SrfEpgProvider(EpgProvider):
    name = 'srf'

    async def fetch_day(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        channel: Channel,
        day: date,
    ) -> list[EpgEntry]:
        data = await fetch_json(client, monitor, f'{API}/{day.isoformat()}.json')
        want_title = (channel.epg_channel_id or '').lower()
        entries: list[EpgEntry] = []
        for guide in data.get('programGuide', []):
            ch_title = (guide.get('channel', {}).get('title') or '').lower()
            if ch_title != want_title:
                continue
            for prog in guide.get('programList', []):
                start_s, end_s = prog.get('startTime'), prog.get('endTime')
                title = prog.get('title')
                if not (start_s and end_s and title):
                    continue
                entries.append(
                    EpgEntry(
                        provider=self.name,
                        channel_id=channel.id,
                        start=datetime.fromisoformat(start_s),
                        end=datetime.fromisoformat(end_s),
                        title=title,
                        subtitle=prog.get('subtitle'),
                        description=prog.get('lead'),
                    )
                )
        return entries


register(SrfEpgProvider())
