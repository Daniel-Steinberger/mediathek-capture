"""EPG über den ZDF-Futura-Endpunkt (mediathekV2).

Hinweis: Der ältere Weg über api.zdf.de (mit API-Key) liefert inzwischen 403;
dieser Endpunkt funktioniert ohne Authentifizierung.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx

from ..models import Channel, EpgEntry
from ..net import ConnectivityMonitor
from .base import EpgProvider, fetch_json, register

log = logging.getLogger(__name__)

API = 'https://zdf-prod-futura.zdf.de/mediathekV2/live-tv'
TZ = ZoneInfo('Europe/Berlin')

# unsere epg_channel_id -> Cluster-Name im Futura-JSON
CLUSTER_NAMES = {
    'zdf': 'ZDF',
    'zdfneo': 'ZDFneo',
    'zdfinfo': 'ZDFinfo',
    '3sat': '3sat',
    'phoenix': 'PHOENIX',
    'kika': 'KI.KA',
    'arte': 'arte',
}


def _parse_airtime(value: str) -> datetime:
    """ "03.07.2026 07:05" (Europe/Berlin) -> aware datetime."""
    return datetime.strptime(value, '%d.%m.%Y %H:%M').replace(tzinfo=TZ)


class ZdfEpgProvider(EpgProvider):
    name = 'zdf'

    async def fetch_day(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        channel: Channel,
        day: date,
    ) -> list[EpgEntry]:
        cluster_name = CLUSTER_NAMES.get(channel.epg_channel_id or '', channel.epg_channel_id)
        data = await fetch_json(client, monitor, f'{API}/{day.isoformat()}')
        entries: list[EpgEntry] = []
        for cluster in data.get('epgCluster', []):
            if cluster.get('channel') != cluster_name:
                continue
            for teaser in cluster.get('teaser', []):
                airtime = teaser.get('airtime')
                airtime_end = teaser.get('airtimeEnd')
                title = teaser.get('titel') or teaser.get('headline')
                if not (airtime and airtime_end and title):
                    continue
                try:
                    start = _parse_airtime(airtime)
                    end = _parse_airtime(airtime_end)
                except ValueError:
                    continue
                entries.append(
                    EpgEntry(
                        provider=self.name,
                        channel_id=channel.id,
                        start=start,
                        end=end,
                        title=title,
                        subtitle=teaser.get('headline') or None,
                        description=teaser.get('beschreibung'),
                    )
                )
        return entries


register(ZdfEpgProvider())
