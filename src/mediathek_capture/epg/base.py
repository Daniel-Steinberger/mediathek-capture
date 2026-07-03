"""EPG-Provider-Abstraktion und Registry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from typing import Any

import httpx

from ..models import Channel, EpgEntry
from ..net import ConnectivityMonitor


class EpgError(Exception):
    pass


class EpgProvider(ABC):
    """Liefert das Tagesprogramm eines Senders."""

    name: str = ''

    @abstractmethod
    async def fetch_day(
        self,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        channel: Channel,
        day: date,
    ) -> list[EpgEntry]: ...


_registry: dict[str, EpgProvider] = {}


def register(provider: EpgProvider) -> None:
    _registry[provider.name] = provider


def provider_for(channel: Channel) -> EpgProvider | None:
    if not channel.epg_provider:
        return None
    _ensure_loaded()
    return _registry.get(channel.epg_provider)


def _ensure_loaded() -> None:
    if _registry:
        return
    from . import ard, orf, srf, zdf  # noqa: F401  (registrieren sich selbst)


async def fetch_json(
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    url: str,
    auth: tuple[str, str] | None = None,
) -> Any:
    resp = await monitor.guarded(lambda: client.get(url, auth=auth))
    resp.raise_for_status()
    return resp.json()
