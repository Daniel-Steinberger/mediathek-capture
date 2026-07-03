"""VOD-Suche über die MediathekViewWeb-API (alle ÖR-Mediatheken)."""

from __future__ import annotations

import json
import logging
from datetime import datetime

import httpx
from pydantic import BaseModel

from ..net import ConnectivityMonitor

log = logging.getLogger(__name__)

API = "https://mediathekviewweb.de/api/query"


class VodResult(BaseModel):
    channel: str
    topic: str
    title: str
    timestamp: datetime | None
    duration_s: int | None
    description: str | None = None
    url_video: str | None = None
    url_video_hd: str | None = None
    url_video_low: str | None = None

    @property
    def best_url(self) -> str | None:
        return self.url_video_hd or self.url_video or self.url_video_low


async def search_vod(
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    query: str,
    size: int = 30,
    everywhere: bool = True,
) -> list[VodResult]:
    payload = {
        "queries": [
            {
                "fields": ["title", "topic"],
                "query": query,
            }
        ],
        "sortBy": "timestamp",
        "sortOrder": "desc",
        "future": False,
        "offset": 0,
        "size": size,
    }
    # Die API erwartet den JSON-Body mit Content-Type text/plain
    resp = await monitor.guarded(
        lambda: client.post(
            API,
            content=json.dumps(payload),
            headers={"Content-Type": "text/plain"},
        )
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("err"):
        raise RuntimeError(f"MediathekViewWeb: {data['err']}")

    results: list[VodResult] = []
    for item in data.get("result", {}).get("results", []):
        ts = item.get("timestamp")
        results.append(
            VodResult(
                channel=item.get("channel", ""),
                topic=item.get("topic", ""),
                title=item.get("title", ""),
                timestamp=datetime.fromtimestamp(ts).astimezone() if ts else None,
                duration_s=item.get("duration"),
                description=item.get("description"),
                url_video=item.get("url_video") or None,
                url_video_hd=item.get("url_video_hd") or None,
                url_video_low=item.get("url_video_low") or None,
            )
        )
    return results
