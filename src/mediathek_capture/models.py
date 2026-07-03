"""Zentrale Datenmodelle für mediathek-capture."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field


class Rendition(BaseModel):
    """Eine wählbare Video-/Audio-Variante aus einer Master-Playlist."""

    kind: Literal["video", "audio", "muxed"]
    group_id: str | None = None
    name: str | None = None
    language: str | None = None
    bandwidth: int | None = None
    resolution: str | None = None  # z.B. "1920x1080"
    codecs: str | None = None
    playlist_url: str

    @property
    def label(self) -> str:
        if self.kind in ("video", "muxed"):
            res = self.resolution or "?"
            mbit = f"{self.bandwidth / 1_000_000:.1f} Mbit/s" if self.bandwidth else "?"
            return f"{res} ({mbit})"
        lang = self.language or self.name or self.group_id or "?"
        return f"Audio {lang}"


class UrlField(BaseModel):
    """Eine variable Zahlengruppe in einer Segment-URL als Funktion der
    (monotonen) Segmentnummer n (= HLS MEDIA-SEQUENCE).

    affine: v = n + base
    ring:   v = ((n + offset) % modulus) + base   (Zähler, der umläuft)
    div:    v = ((n + offset) // modulus) + base  (Blockordner)
    """

    kind: Literal["affine", "ring", "div"]
    width: int
    offset: int = 0
    modulus: int | None = None
    base: int = 0

    def value_for(self, n: int) -> int:
        if self.kind == "affine":
            return n + self.base
        assert self.modulus
        if self.kind == "ring":
            return ((n + self.offset) % self.modulus) + self.base
        return ((n + self.offset) // self.modulus) + self.base


class SegmentTemplate(BaseModel):
    """Erkanntes Namensschema der Segment-URLs einer Media-Playlist.

    Erlaubt das Berechnen von Segment-URLs für beliebige Segmentnummern
    (auch außerhalb des Playlist-Fensters) sowie die Zuordnung
    Segmentnummer <-> Uhrzeit über einen Zeitanker. Nummernbasis ist die
    HLS MEDIA-SEQUENCE, die im Gegensatz zu Dateinamen-Zählern (die z.B.
    beim SWR alle 2000 Segmente umlaufen) monoton ist.
    """

    template: str  # URL ohne Query, mit Platzhaltern {0}, {1}, ...
    fields: list[UrlField]
    query: str = ""  # Query-String (Token!) der Playlist-Segmente
    seg_duration: float  # Median der EXTINF-Dauern
    ref_n: int  # Zeitanker: Segmentnummer ...
    ref_time: datetime | None = None  # ... und zugehörige EXT-X-PROGRAM-DATE-TIME
    media_playlist_url: str

    def url_for(self, n: int) -> str:
        url = self.template
        for i, f in enumerate(self.fields):
            url = url.replace("{%d}" % i, f"{f.value_for(n):0{f.width}d}")
        if self.query:
            url += "?" + self.query
        return url

    def time_for(self, n: int) -> datetime | None:
        if self.ref_time is None:
            return None
        return self.ref_time + timedelta(seconds=(n - self.ref_n) * self.seg_duration)

    def n_for(self, t: datetime) -> int | None:
        if self.ref_time is None:
            return None
        return self.ref_n + round((t - self.ref_time).total_seconds() / self.seg_duration)


class SegmentRef(BaseModel):
    """Ein einzelnes AV-Segment einer Aufnahme-Session."""

    n: int
    url: str
    local_name: str  # Dateiname relativ zum Spur-Verzeichnis
    duration: float | None = None
    wall_time: datetime | None = None
    size: int | None = None
    discontinuity: bool = False
    state: Literal["pending", "done", "missing"] = "pending"


class TrackState(BaseModel):
    """Zustand einer Spur (Video oder Audio) innerhalb einer Session."""

    rendition: Rendition
    template: SegmentTemplate | None = None
    init_local_name: str | None = None  # fMP4-Init-Segment (EXT-X-MAP), falls vorhanden


class RecordingSession(BaseModel):
    """Metadaten einer Aufnahme; liegt als session.json im Session-Ordner."""

    id: str
    channel_id: str
    channel_name: str
    title: str
    created_at: datetime
    master_url: str
    video: TrackState | None = None
    audio: TrackState | None = None
    target_start: datetime | None = None
    target_end: datetime | None = None
    epg_ref: dict | None = None
    status: Literal["recording", "stopped", "complete", "partial"] = "recording"

    @property
    def tracks(self) -> list[tuple[str, TrackState]]:
        out: list[tuple[str, TrackState]] = []
        if self.video:
            out.append(("video", self.video))
        if self.audio:
            out.append(("audio", self.audio))
        return out


class EpgEntry(BaseModel):
    """Ein Programmeintrag (eine Sendung) aus einem EPG-Provider."""

    provider: str
    channel_id: str  # unsere Channel-ID (channels.json)
    start: datetime
    end: datetime
    title: str
    subtitle: str | None = None
    description: str | None = None

    @property
    def duration_min(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)


class TimerJob(BaseModel):
    """Geplante Aufnahme in der Zukunft."""

    id: str
    channel_id: str
    title: str
    start: datetime
    end: datetime
    pre_pad_s: int = 120
    post_pad_s: int = 600
    quality: str = "best"  # "best" | "<höhe>p" z.B. "720p"
    audio_language: str | None = None
    state: Literal["scheduled", "running", "done", "failed", "missed"] = "scheduled"
    session_id: str | None = None
    epg_ref: dict | None = None


class Channel(BaseModel):
    """Ein Sender mit Livestream-URL und EPG-Zuordnung."""

    id: str
    name: str
    master_url: str
    group: str = ""
    epg_provider: str | None = None  # "ard" | "zdf" | "orf" | "srf"
    epg_channel_id: str | None = None
