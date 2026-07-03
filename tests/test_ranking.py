"""Tests des Such-Rankings: konkretere Treffer stehen weiter oben."""

from datetime import datetime, timedelta, timezone

from mediathek_capture.models import EpgEntry
from mediathek_capture.search.ranking import search_epg


def entry(title: str, subtitle: str | None = None, hour: int = 12) -> EpgEntry:
    start = datetime(2026, 7, 3, hour, 0, tzinfo=timezone.utc)
    return EpgEntry(
        provider="test",
        channel_id="test",
        start=start,
        end=start + timedelta(minutes=30),
        title=title,
        subtitle=subtitle,
    )


def test_tier_order():
    entries = [
        entry("Sportschau Club"),          # Präfix
        entry("Die Sportschau"),           # Substring
        entry("Sportschau"),               # exakt
        entry("Sportstudio"),              # fuzzy/nah
        entry("Rockpalast"),               # irrelevant
    ]
    ranked = search_epg("sportschau", entries)
    titles = [r.entry.title for r in ranked]
    assert titles[0] == "Sportschau"
    assert titles[1] == "Sportschau Club"
    assert "Die Sportschau" in titles[:3]
    assert "Rockpalast" not in titles


def test_exact_beats_everything_regardless_of_time():
    entries = [
        entry("Tagesschau in 100 Sekunden", hour=8),
        entry("Tagesschau", hour=20),
    ]
    ranked = search_epg("tagesschau", entries)
    assert ranked[0].entry.title == "Tagesschau"


def test_same_tier_sorted_by_start_time():
    entries = [entry("Tagesschau", hour=20), entry("Tagesschau", hour=9)]
    ranked = search_epg("tagesschau", entries)
    assert ranked[0].entry.start.hour == 9


def test_fuzzy_matches_typo():
    entries = [entry("Wintersport: Biathlon Weltcup")]
    ranked = search_epg("biatlon weltcup", entries)  # Tippfehler
    assert ranked and ranked[0].entry.title == "Wintersport: Biathlon Weltcup"


def test_subtitle_is_searched():
    entries = [entry("Rockpalast", subtitle="Crossroads Festival 2026")]
    ranked = search_epg("crossroads", entries)
    assert ranked
