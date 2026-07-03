"""Freitext-Suche über EPG-Einträge mit Stufen-Ranking.

Je konkreter der Treffer, desto höher der Rang:
  Tier 4: exakter Titel  >  Tier 3: Titel-Präfix  >  Tier 2: Wortgrenze/
  Substring  >  Tier 1: Fuzzy (rapidfuzz). Innerhalb eines Tiers nach Score,
  dann nach Startzeit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from rapidfuzz import fuzz

from ..models import EpgEntry

FUZZY_MIN_SCORE = 55.0


@dataclass
class RankedEntry:
    entry: EpgEntry
    tier: int
    score: float

    @property
    def sort_key(self) -> tuple[int, float, datetime]:
        return (-self.tier, -self.score, self.entry.start)


def _normalize(text: str) -> str:
    return re.sub(r'\s+', ' ', text.casefold().strip())


def score_entry(query_norm: str, entry: EpgEntry) -> RankedEntry | None:
    title = _normalize(entry.title)
    haystack = title
    if entry.subtitle:
        haystack = f'{title} {_normalize(entry.subtitle)}'

    if title == query_norm:
        return RankedEntry(entry, 4, 100.0)
    if title.startswith(query_norm):
        return RankedEntry(entry, 3, 100.0 - (len(title) - len(query_norm)) * 0.1)
    if re.search(rf'\b{re.escape(query_norm)}', haystack):
        return RankedEntry(entry, 2, 100.0 - (len(haystack) - len(query_norm)) * 0.05)
    if query_norm in haystack:
        return RankedEntry(entry, 2, 80.0)
    fscore = fuzz.token_set_ratio(query_norm, haystack)
    if fscore >= FUZZY_MIN_SCORE:
        return RankedEntry(entry, 1, fscore)
    return None


def search_epg(query: str, entries: list[EpgEntry], limit: int = 50) -> list[RankedEntry]:
    query_norm = _normalize(query)
    if not query_norm:
        return []
    ranked = [r for e in entries if (r := score_entry(query_norm, e)) is not None]
    ranked.sort(key=lambda r: r.sort_key)
    return ranked[:limit]
