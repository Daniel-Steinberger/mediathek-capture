"""Timeshift-Vorschau ohne Download: lokal generierte VOD-Playlist.

Über das erkannte SegmentTemplate und Rückwärts-Probing wird eine lokale
m3u8 erzeugt, die per absoluter https-URL alle CDN-Segmente vom ältesten
noch verfügbaren bis zur Live-Kante referenziert. mpv spielt daraus direkt
und kann über den gesamten Zeitraum seeken; auf Platte landen nur winzige
Playlist-Textdateien.

Hinweise:
- Der abspielende Player braucht für lokale Playlists mit https-Segmenten
  eine protocol_whitelist inkl. http,https,tcp,tls (setzt das MpvWidget).
- Die Playlist ist ein fixierter VOD-Schnappschuss bis "jetzt minus
  Hold-back"; `refresh_timeshift` rückt die Live-Kante nach und übernimmt
  rotierte Token-Queries.
- Da alle EXTINF-Dauern uniform `seg_duration` sind, ist die Zuordnung
  Playlist-Position <-> Wanduhr exakt linear.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ..config import AppConfig
from ..hls.playlist import MasterInfo, MediaPlaylistInfo, load_master, load_media
from ..models import Channel, EpgEntry, Rendition, SegmentTemplate
from ..net import ConnectivityMonitor
from ..probing.prober import Prober, TokenExpired
from ..probing.schema import SchemaNotRecognized, detect_template
from ..storage.paths import atomic_write_text


class TimeshiftUnavailable(Exception):
    """Kein URL-Schema oder kein PDT-Zeitanker: Timeshift nicht möglich."""


@dataclass
class TimeshiftSource:
    """Fertige Timeshift-Quelle: lokale Playlist(s) plus Zeit-Mapping."""

    channel: Channel
    master: MasterInfo
    video: Rendition
    audio: Rendition | None
    video_template: SegmentTemplate
    audio_template: SegmentTemplate | None
    oldest_n: int
    edge_n: int  # letztes enthaltenes Video-Segment (inklusive)
    start_time: datetime
    end_time: datetime
    playlist_path: Path  # master.m3u8 (getrenntes Audio) oder video.m3u8
    out_dir: Path
    lookback_s: float
    video_init_url: str | None = None  # fMP4-Init (EXT-X-MAP), falls vorhanden
    audio_init_url: str | None = None

    @property
    def duration_s(self) -> float:
        return (self.end_time - self.start_time).total_seconds()

    def time_at(self, pos_s: float) -> datetime:
        """Wanduhrzeit an einer Playlist-Position (Sekunden ab Anfang)."""
        return self.start_time + timedelta(seconds=pos_s)

    def pos_for(self, t: datetime) -> float:
        """Playlist-Position für eine Wanduhrzeit, geklemmt auf [0, Dauer]."""
        pos = (t - self.start_time).total_seconds()
        return max(0.0, min(self.duration_s, pos))


def epg_blocks(
    entries: Iterable[EpgEntry], source: TimeshiftSource
) -> list[tuple[float, float, str]]:
    """EPG-Einträge als (start_s, end_s, Titel) in Playlist-Sekunden.

    Bewusst UNgeklemmt: Anfänge vor dem verfügbaren Bereich sind negativ,
    Enden hinter der Live-Kante liegen jenseits der Dauer. Die Timeline
    zeichnet abgeschnittene Blöcke mit Pfeilen und kann so auf echte
    Sendungsgrenzen ausrichten (Zukunftsbereich).
    """
    blocks: list[tuple[float, float, str]] = []
    for e in sorted(entries, key=lambda e: e.start):
        if e.end <= source.start_time or e.start >= source.end_time:
            continue
        start_s = (e.start - source.start_time).total_seconds()
        end_s = (e.end - source.start_time).total_seconds()
        blocks.append((start_s, end_s, e.title))
    return blocks


def _render_media_playlist(
    tpl: SegmentTemplate, first_n: int, last_n: int, init_url: str | None
) -> str:
    lines = [
        '#EXTM3U',
        '#EXT-X-VERSION:6',
        f'#EXT-X-TARGETDURATION:{math.ceil(tpl.seg_duration) + 1}',
        '#EXT-X-PLAYLIST-TYPE:VOD',
        '#EXT-X-MEDIA-SEQUENCE:0',
    ]
    if init_url:
        lines.append(f'#EXT-X-MAP:URI="{init_url}"')
    for n in range(first_n, last_n + 1):
        lines.append(f'#EXTINF:{tpl.seg_duration:.5f},')
        lines.append(tpl.url_for(n))
    lines.append('#EXT-X-ENDLIST')
    return '\n'.join(lines) + '\n'


def _render_master_playlist(video: Rendition, audio: Rendition) -> str:
    name = audio.name or audio.language or 'Audio'
    lang = f',LANGUAGE="{audio.language}"' if audio.language else ''
    attrs = [f'BANDWIDTH={video.bandwidth or 1}']
    if video.resolution:
        attrs.append(f'RESOLUTION={video.resolution}')
    if video.codecs:
        attrs.append(f'CODECS="{video.codecs}"')
    attrs.append('AUDIO="ts"')
    lines = [
        '#EXTM3U',
        '#EXT-X-VERSION:6',
        f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="ts",NAME="{name}"{lang},'
        'DEFAULT=YES,AUTOSELECT=YES,URI="audio.m3u8"',
        '#EXT-X-STREAM-INF:' + ','.join(attrs),
        'video.m3u8',
    ]
    return '\n'.join(lines) + '\n'


async def _prepare_track(
    client: httpx.AsyncClient, monitor: ConnectivityMonitor, playlist_url: str
) -> tuple[MediaPlaylistInfo, SegmentTemplate]:
    """Media-Playlist laden und Template mit Zeitanker ableiten."""
    media = await load_media(client, monitor, playlist_url)
    try:
        tpl = detect_template(media)
    except SchemaNotRecognized as e:
        raise TimeshiftUnavailable(f'Kein URL-Schema erkennbar: {e}') from e
    if tpl.ref_time is None:
        raise TimeshiftUnavailable('Kein Zeitanker (EXT-X-PROGRAM-DATE-TIME) in der Playlist')
    return media, tpl


def _edge_n(media: MediaPlaylistInfo, cfg: AppConfig) -> int:
    edge = media.media_sequence + len(media.segments) - 1
    if not media.endlist:
        edge -= cfg.timeshift_hold_back_segments
    return max(edge, media.media_sequence)


async def _probe_oldest(
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    cfg: AppConfig,
    tpl: SegmentTemplate,
    known_good_n: int,
    on_progress: Callable[[str], None] | None,
) -> tuple[int, float]:
    """Ältestes verfügbares Segment; bei Token-Ablauf ein Retry mit frischer Query."""

    def make_prober() -> Prober:
        return Prober(
            tpl,
            client,
            monitor,
            concurrency=cfg.probe_concurrency,
            window_k=cfg.probe_window_k,
            on_progress=on_progress,
        )

    try:
        result = await make_prober().find_oldest(known_good_n, cfg.probe_max_lookback_s)
    except TokenExpired:
        # Query (Token) aus einer frischen Playlist übernehmen und einmal wiederholen
        media = await load_media(client, monitor, tpl.media_playlist_url)
        tpl.query = urlsplit(media.segments[-1].url).query
        try:
            result = await make_prober().find_oldest(known_good_n, cfg.probe_max_lookback_s)
        except TokenExpired as e:
            raise TimeshiftUnavailable('Segment-Token abgelaufen, Probing nicht möglich') from e
    return result.oldest_n, result.lookback_s


def _write_playlists(
    out_dir: Path,
    video: Rendition,
    audio: Rendition | None,
    video_tpl: SegmentTemplate,
    audio_tpl: SegmentTemplate | None,
    oldest_n: int,
    edge_n: int,
    video_init: str | None,
    audio_init: str | None,
    start_time: datetime,
    end_time: datetime,
) -> Path:
    atomic_write_text(
        out_dir / 'video.m3u8', _render_media_playlist(video_tpl, oldest_n, edge_n, video_init)
    )
    if audio is None or audio_tpl is None:
        return out_dir / 'video.m3u8'
    a_start = audio_tpl.n_for(start_time)
    a_end = audio_tpl.n_for(end_time)
    assert a_start is not None and a_end is not None  # ref_time in _prepare_track geprüft
    atomic_write_text(
        out_dir / 'audio.m3u8',
        _render_media_playlist(audio_tpl, a_start, max(a_start, a_end - 1), audio_init),
    )
    atomic_write_text(out_dir / 'master.m3u8', _render_master_playlist(video, audio))
    return out_dir / 'master.m3u8'


async def build_timeshift(
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    cfg: AppConfig,
    channel: Channel,
    out_dir: Path,
    quality: str = 'best',
    audio_language: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> TimeshiftSource:
    """Baut die Timeshift-Quelle: Probing + lokale Playlist(s) schreiben."""
    master = await load_master(client, monitor, channel.master_url)
    video = master.video_by_quality(quality)
    if video is None:
        raise TimeshiftUnavailable('Keine Video-Variante in der Master-Playlist')

    video_media, video_tpl = await _prepare_track(client, monitor, video.playlist_url)

    audio = master.audio_by_language(audio_language) if video.kind == 'video' else None
    audio_media: MediaPlaylistInfo | None = None
    audio_tpl: SegmentTemplate | None = None
    if audio is not None:
        try:
            audio_media, audio_tpl = await _prepare_track(client, monitor, audio.playlist_url)
        except TimeshiftUnavailable:
            # Nie stumm abspielen: auf eine gemuxte Variante ausweichen
            muxed = next((r for r in master.videos if r.kind == 'muxed'), None)
            if muxed is None:
                raise
            video, audio = muxed, None
            video_media, video_tpl = await _prepare_track(client, monitor, muxed.playlist_url)

    edge = _edge_n(video_media, cfg)
    oldest_n, lookback_s = await _probe_oldest(
        client, monitor, cfg, video_tpl, video_media.media_sequence, on_progress
    )

    start_time = video_tpl.time_for(oldest_n)
    end_time = video_tpl.time_for(edge)
    assert start_time is not None and end_time is not None  # ref_time geprüft
    end_time += timedelta(seconds=video_tpl.seg_duration)

    playlist_path = _write_playlists(
        out_dir,
        video,
        audio,
        video_tpl,
        audio_tpl,
        oldest_n,
        edge,
        video_media.init_url,
        audio_media.init_url if audio_media else None,
        start_time,
        end_time,
    )
    return TimeshiftSource(
        channel=channel,
        master=master,
        video=video,
        audio=audio,
        video_template=video_tpl,
        audio_template=audio_tpl,
        oldest_n=oldest_n,
        edge_n=edge,
        start_time=start_time,
        end_time=end_time,
        playlist_path=playlist_path,
        out_dir=out_dir,
        lookback_s=lookback_s,
        video_init_url=video_media.init_url,
        audio_init_url=audio_media.init_url if audio_media else None,
    )


def write_timeshift_window(
    source: TimeshiftSource, start_pos_s: float, lead_s: float = 30.0
) -> tuple[Path, float]:
    """Playlists als Fenster ab kurz vor ``start_pos_s`` neu schreiben.

    ffmpeg/mpv proben beim Öffnen am Playlist-Anfang; bei vielen Stunden
    Historie hieße das: uralte Segmente laden, dann seeken. Ein Fenster,
    das erst kurz vor der Zielposition beginnt (bis zur Live-Kante),
    öffnet dagegen sofort. Rein lokal, kein Netzzugriff.

    Liefert (playlist_path, fensterstart) mit fensterstart in
    Timeline-Sekunden: Position im Fenster + fensterstart = Timeline.
    """
    seg = source.video_template.seg_duration
    offset_segs = max(0, int((start_pos_s - lead_s) / seg))
    first_n = source.oldest_n + offset_segs
    window_start = offset_segs * seg
    path = _write_playlists(
        source.out_dir,
        source.video,
        source.audio,
        source.video_template,
        source.audio_template,
        first_n,
        source.edge_n,
        source.video_init_url,
        source.audio_init_url,
        source.time_at(window_start),
        source.end_time,
    )
    return path, window_start


async def refresh_timeshift(
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    cfg: AppConfig,
    source: TimeshiftSource,
) -> TimeshiftSource:
    """Live-Kante nachrücken und rotierte Token-Queries übernehmen.

    Kein erneutes Probing: der ältere Rand veraltet nur langsam;
    `oldest_n`/`start_time` bleiben unverändert.
    """
    video_media = await load_media(client, monitor, source.video_template.media_playlist_url)
    source.video_template.query = urlsplit(video_media.segments[-1].url).query
    audio_media: MediaPlaylistInfo | None = None
    if source.audio_template is not None:
        audio_media = await load_media(client, monitor, source.audio_template.media_playlist_url)
        source.audio_template.query = urlsplit(audio_media.segments[-1].url).query

    edge = max(source.edge_n, _edge_n(video_media, cfg))
    end_time = source.video_template.time_for(edge)
    assert end_time is not None  # Zeitanker war beim Bau vorhanden
    end_time += timedelta(seconds=source.video_template.seg_duration)

    _write_playlists(
        source.out_dir,
        source.video,
        source.audio,
        source.video_template,
        source.audio_template,
        source.oldest_n,
        edge,
        video_media.init_url,
        audio_media.init_url if audio_media else None,
        source.start_time,
        end_time,
    )
    return replace(
        source,
        edge_n=edge,
        end_time=end_time,
        video_init_url=video_media.init_url,
        audio_init_url=audio_media.init_url if audio_media else source.audio_init_url,
    )
