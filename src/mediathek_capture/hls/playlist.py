"""Laden und Parsen von HLS-Master- und Media-Playlists (Lib: m3u8)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import httpx
import m3u8

from ..models import Rendition
from ..net import ConnectivityMonitor, fetch_text


@dataclass
class SegmentInfo:
    url: str  # absolute URL (inkl. Query)
    duration: float
    program_date_time: datetime | None
    discontinuity: bool


@dataclass
class MediaPlaylistInfo:
    url: str
    target_duration: float
    endlist: bool
    init_url: str | None  # EXT-X-MAP (fMP4)
    media_sequence: int = 0  # Fallback-Nummerierung, wenn kein Template erkennbar
    segments: list[SegmentInfo] = field(default_factory=list)


@dataclass
class MasterInfo:
    url: str
    videos: list[Rendition] = field(default_factory=list)
    audios: list[Rendition] = field(default_factory=list)

    @property
    def default_video(self) -> Rendition | None:
        return self.videos[0] if self.videos else None

    def video_by_quality(self, quality: str) -> Rendition | None:
        """quality: "best" oder z.B. "720p"."""
        if not self.videos:
            return None
        if quality == 'best':
            return self.videos[0]
        want = quality.rstrip('p')
        for r in self.videos:
            if r.resolution and r.resolution.split('x')[-1] == want:
                return r
        return self.videos[0]

    def audio_by_language(self, language: str | None) -> Rendition | None:
        if not self.audios:
            return None
        if language:
            for r in self.audios:
                if (r.language or '').lower().startswith(language.lower()):
                    return r
        return self.audios[0]


def pick_renditions(
    master: MasterInfo, quality: str, audio_language: str | None
) -> tuple[Rendition, Rendition | None]:
    """Video nach Qualität wählen; Audio nur bei getrennter Tonspur."""
    video = master.video_by_quality(quality)
    if video is None:
        raise RuntimeError('Keine Video-Rendition gefunden')
    audio = master.audio_by_language(audio_language) if video.kind == 'video' else None
    return video, audio


async def load_master(
    client: httpx.AsyncClient, monitor: ConnectivityMonitor, url: str
) -> MasterInfo:
    text = await fetch_text(client, monitor, url)
    pl = m3u8.loads(text, uri=url)
    info = MasterInfo(url=url)

    if not pl.is_variant:
        # Direkt eine Media-Playlist: eine einzige gemuxte "Variante"
        info.videos.append(Rendition(kind='muxed', playlist_url=url))
        return info

    audio_groups_with_uri: set[str] = set()
    for media in pl.media:
        if media.type == 'AUDIO' and media.uri:
            audio_groups_with_uri.add(media.group_id)
            info.audios.append(
                Rendition(
                    kind='audio',
                    group_id=media.group_id,
                    name=media.name,
                    language=media.language,
                    playlist_url=media.absolute_uri,
                )
            )

    seen: set[tuple] = set()
    for variant in pl.playlists:
        si = variant.stream_info
        res = f'{si.resolution[0]}x{si.resolution[1]}' if si.resolution else None
        key = (res, si.bandwidth)
        if key in seen:
            continue
        seen.add(key)
        kind = 'video' if (si.audio and si.audio in audio_groups_with_uri) else 'muxed'
        info.videos.append(
            Rendition(
                kind=kind,
                group_id=si.audio,
                bandwidth=si.bandwidth,
                resolution=res,
                codecs=si.codecs,
                playlist_url=variant.absolute_uri,
            )
        )
    info.videos.sort(key=lambda r: r.bandwidth or 0, reverse=True)
    return info


async def load_media(
    client: httpx.AsyncClient, monitor: ConnectivityMonitor, url: str
) -> MediaPlaylistInfo:
    text = await fetch_text(client, monitor, url)
    pl = m3u8.loads(text, uri=url)

    init_url = None
    if pl.segment_map:
        init_url = pl.segment_map[0].absolute_uri

    info = MediaPlaylistInfo(
        url=url,
        target_duration=float(pl.target_duration or 6),
        endlist=bool(pl.is_endlist),
        init_url=init_url,
        media_sequence=int(pl.media_sequence or 0),
    )
    for seg in pl.segments:
        info.segments.append(
            SegmentInfo(
                url=seg.absolute_uri,
                duration=float(seg.duration or info.target_duration),
                # current_program_date_time wird von m3u8 aus dem letzten
                # expliziten EXT-X-PROGRAM-DATE-TIME fortgeschrieben
                program_date_time=seg.current_program_date_time,
                discontinuity=bool(seg.discontinuity),
            )
        )
    return info
