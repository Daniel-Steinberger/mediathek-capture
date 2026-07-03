"""EPG über die (undokumentierte) ARD-Programm-API.

Deckt die ARD-Familie ab: daserste, br, hr, mdr, ndr, radiobremen, rbb, sr,
swr, wdr, one, alpha, tagesschau24 sowie arte, kika, 3sat, phoenix.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

import httpx

from ..models import Channel, EpgEntry
from ..net import ConnectivityMonitor
from .base import EpgProvider, fetch_json, register

log = logging.getLogger(__name__)

API = "https://programm-api.ard.de/program/api/program"


class ArdEpgProvider(EpgProvider):
    name = "ard"

    async def fetch_day(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        channel: Channel,
        day: date,
    ) -> list[EpgEntry]:
        url = f"{API}?day={day.isoformat()}&channelIds={channel.epg_channel_id}"
        data = await fetch_json(client, monitor, url)
        entries: list[EpgEntry] = []
        for ch in data.get("channels", []):
            slots = ch.get("timeSlots", [])
            # timeSlots ist eine Liste von Tagesabschnitten mit je einer Liste
            flat = (
                item
                for part in slots
                for item in (part if isinstance(part, list) else [part])
            )
            for item in flat:
                start_s = item.get("beginNet") or item.get("broadcastBegin")
                if not start_s or not item.get("title"):
                    continue
                start = datetime.fromisoformat(start_s)
                end_s = item.get("broadcastEnd")
                if end_s:
                    end = datetime.fromisoformat(end_s)
                else:
                    end = start + timedelta(seconds=item.get("duration") or 0)
                entries.append(
                    EpgEntry(
                        provider=self.name,
                        channel_id=channel.id,
                        start=start,
                        end=end,
                        title=item["title"],
                        subtitle=item.get("subline"),
                    )
                )
        return entries


register(ArdEpgProvider())
