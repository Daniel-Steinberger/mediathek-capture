"""Laden und Nachschlagen der mitgelieferten Senderliste."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources

from .models import Channel


@lru_cache(maxsize=1)
def all_channels() -> list[Channel]:
    raw = resources.files("mediathek_capture.data").joinpath("channels.json").read_text("utf-8")
    return [Channel(**entry) for entry in json.loads(raw)]


def get_channel(id_or_name: str) -> Channel:
    """Findet einen Sender per ID oder (case-insensitivem) Namen."""
    needle = id_or_name.strip().lower()
    for ch in all_channels():
        if ch.id == needle or ch.name.lower() == needle:
            return ch
    matches = [ch for ch in all_channels() if needle in ch.name.lower() or needle in ch.id]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise KeyError(f"Unbekannter Sender: {id_or_name!r}")
    names = ", ".join(ch.id for ch in matches)
    raise KeyError(f"Mehrdeutiger Sender {id_or_name!r}: {names}")
