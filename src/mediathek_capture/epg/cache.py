"""SQLite-Cache für EPG-Daten (TTL-basiert, Tages-Granularität)."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path

import httpx

from ..models import Channel, EpgEntry
from ..net import ConnectivityMonitor
from .base import provider_for

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS epg_entries (
    channel_id TEXT NOT NULL,
    day TEXT NOT NULL,
    provider TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    title TEXT NOT NULL,
    subtitle TEXT,
    description TEXT
);
CREATE INDEX IF NOT EXISTS idx_epg_channel_day ON epg_entries (channel_id, day);
CREATE TABLE IF NOT EXISTS epg_fetches (
    channel_id TEXT NOT NULL,
    day TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (channel_id, day)
);
"""


class EpgCache:
    def __init__(self, db_path: Path, ttl_s: int = 6 * 3600) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path)
        self._db.executescript(SCHEMA)
        self.ttl_s = ttl_s

    def close(self) -> None:
        self._db.close()

    def _is_fresh(self, channel_id: str, day: date) -> bool:
        row = self._db.execute(
            'SELECT fetched_at FROM epg_fetches WHERE channel_id=? AND day=?',
            (channel_id, day.isoformat()),
        ).fetchone()
        return row is not None and (time.time() - row[0]) < self.ttl_s

    def _load(self, channel_id: str, day: date) -> list[EpgEntry]:
        rows = self._db.execute(
            'SELECT provider, start, end, title, subtitle, description '
            'FROM epg_entries WHERE channel_id=? AND day=? ORDER BY start',
            (channel_id, day.isoformat()),
        ).fetchall()
        return [
            EpgEntry(
                provider=r[0],
                channel_id=channel_id,
                start=datetime.fromisoformat(r[1]),
                end=datetime.fromisoformat(r[2]),
                title=r[3],
                subtitle=r[4],
                description=r[5],
            )
            for r in rows
        ]

    def _store(self, channel_id: str, day: date, entries: list[EpgEntry]) -> None:
        with self._db:
            self._db.execute(
                'DELETE FROM epg_entries WHERE channel_id=? AND day=?',
                (channel_id, day.isoformat()),
            )
            self._db.executemany(
                'INSERT INTO epg_entries VALUES (?,?,?,?,?,?,?,?)',
                [
                    (
                        channel_id,
                        day.isoformat(),
                        e.provider,
                        e.start.isoformat(),
                        e.end.isoformat(),
                        e.title,
                        e.subtitle,
                        e.description,
                    )
                    for e in entries
                ],
            )
            self._db.execute(
                'INSERT OR REPLACE INTO epg_fetches VALUES (?,?,?)',
                (channel_id, day.isoformat(), time.time()),
            )

    async def get_day(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        channel: Channel,
        day: date,
        force: bool = False,
    ) -> list[EpgEntry]:
        """Tagesprogramm eines Senders, aus dem Cache oder frisch geladen."""
        if not force and self._is_fresh(channel.id, day):
            return self._load(channel.id, day)
        provider = provider_for(channel)
        if provider is None:
            return []
        try:
            entries = await provider.fetch_day(client, monitor, channel, day)
        except Exception as e:
            log.warning('EPG %s/%s: %s, verwende ggf. alte Daten', channel.id, day, e)
            return self._load(channel.id, day)
        self._store(channel.id, day, entries)
        return entries

    async def get_days(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        channels: list[Channel],
        days: list[date],
        concurrency: int = 6,
    ) -> list[EpgEntry]:
        """EPG mehrerer Sender/Tage parallel einsammeln (für die Suche)."""
        sem = asyncio.Semaphore(concurrency)

        async def one(ch: Channel, d: date) -> list[EpgEntry]:
            async with sem:
                return await self.get_day(client, monitor, ch, d)

        results = await asyncio.gather(
            *(one(ch, d) for ch in channels for d in days if ch.epg_provider)
        )
        return [e for chunk in results for e in chunk]
