"""Optionaler Timeshift-Cache: beim Schauen Segmente lokal speichern.

Ist der Modus aktiv (``timeshift_cache``), lädt die Vorschau die gerade
geschauten Segmente in einen kanalweisen Cache (eigener SessionStore unter
dem Cache-Verzeichnis). Startet später eine Aufnahme über denselben
Zeitraum, werden die gecachten Segmente per Datei-Kopie in die Session
übernommen statt erneut vom CDN geladen; die Player-Timeline hinterlegt
gecachte Bereiche grün wie vorhandene Aufnahmen.
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime
from pathlib import Path

import httpx

from ..config import AppConfig
from ..hls.downloader import SegmentDownloader
from ..models import RecordingSession, TrackState
from ..net import ConnectivityMonitor
from ..recorder.extend import download_range
from ..recorder.session import SessionStore, segment_ext
from .coverage import CoverageRange, session_coverage
from .timeshift import TimeshiftSource

log = logging.getLogger(__name__)

PREFETCH_BEHIND_S = 10.0
PREFETCH_AHEAD_S = 60.0


class TimeshiftCache:
    """Kanalweiser Segment-Cache mit stabiler Session-ID (= Kanal-ID)."""

    def __init__(self, base: Path) -> None:
        self.store = SessionStore(base)

    def session_for(self, source: TimeshiftSource) -> RecordingSession:
        """Cache-Session des Kanals laden bzw. anlegen; Templates aktualisieren.

        Wechselt die Video-Rendition (andere Qualität), wird der Cache
        verworfen: die Segmentnummern wären sonst quer über Qualitäten
        gemischt.
        """
        sid = source.channel.id
        try:
            session = self.store.load(sid)
            video = session.video
            if video is None or video.rendition.playlist_url != source.video.playlist_url:
                shutil.rmtree(self.store.path(sid))
                raise FileNotFoundError(sid)
        except FileNotFoundError:
            session = RecordingSession(
                id=sid,
                channel_id=source.channel.id,
                channel_name=source.channel.name,
                title=f'Timeshift-Cache {source.channel.name}',
                created_at=datetime.now().astimezone(),
                master_url=source.channel.master_url,
                video=TrackState(rendition=source.video),
                audio=TrackState(rendition=source.audio) if source.audio else None,
                status='partial',
            )
            for kind, _track in session.tracks:
                self.store.segment_dir(sid, kind).mkdir(parents=True, exist_ok=True)
        assert session.video is not None
        session.video.template = source.video_template
        if session.audio is not None:
            session.audio.template = source.audio_template
        self.store.save(session)
        return session

    async def prefetch(
        self,
        source: TimeshiftSource,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        cfg: AppConfig,
        center_pos_s: float,
    ) -> None:
        """Segmente rund um die aktuelle Abspielposition in den Cache laden."""
        session = self.session_for(source)
        downloader = SegmentDownloader(client, monitor, per_host=cfg.downloads_per_host)
        lo_t = source.time_at(max(0.0, center_pos_s - PREFETCH_BEHIND_S))
        hi_t = source.time_at(min(source.duration_s, center_pos_s + PREFETCH_AHEAD_S))
        for kind, track in session.tracks:
            tpl = track.template
            if tpl is None:
                continue
            n0, n1 = tpl.n_for(lo_t), tpl.n_for(hi_t)
            if n0 is None or n1 is None:
                continue
            if kind == 'video':
                n0 = max(n0, source.oldest_n)
                n1 = min(n1, source.edge_n)
            init_url = source.video_init_url if kind == 'video' else source.audio_init_url
            if init_url and not track.init_local_name:
                name = 'init' + segment_ext(init_url)
                state, _size = await downloader.download(
                    init_url, self.store.segment_dir(session.id, kind) / name
                )
                if state == 'done':
                    track.init_local_name = name
                    self.store.save(session)
            await download_range(
                session, self.store, downloader, kind, track, list(range(n0, max(n0, n1) + 1))
            )

    def coverage(self, channel_id: str) -> list[CoverageRange]:
        return session_coverage(self.store, channel_id)


def seed_from_cache(
    cache: TimeshiftCache,
    session: RecordingSession,
    store: SessionStore,
    start: datetime,
    end: datetime,
) -> int:
    """Gecachte Segmente des Zeitraums in eine neue Aufnahme-Session kopieren.

    Liefert die Anzahl übernommener Segmente. Passt die Rendition nicht
    (andere Qualität/Tonspur), wird nichts übernommen.
    """
    try:
        cache_session = cache.store.load(session.channel_id)
    except FileNotFoundError:
        return 0
    copied = 0
    cache_tracks = dict(cache_session.tracks)
    for kind, track in session.tracks:
        cache_track = cache_tracks.get(kind)
        if cache_track is None or cache_track.template is None:
            continue
        if track.rendition.playlist_url != cache_track.rendition.playlist_url:
            continue
        n0 = cache_track.template.n_for(start)
        n1 = cache_track.template.n_for(end)
        if n0 is None or n1 is None:
            continue
        cache_segs = cache.store.load_segments(cache_session.id, kind)
        segs = store.load_segments(session.id, kind)
        src_dir = cache.store.segment_dir(cache_session.id, kind)
        dst_dir = store.segment_dir(session.id, kind)
        for n in range(n0, n1 + 1):
            ref = cache_segs.get(n)
            if ref is None or ref.state != 'done':
                continue
            src_file = src_dir / ref.local_name
            if not src_file.exists():
                continue
            shutil.copy2(src_file, dst_dir / ref.local_name)
            segs[n] = ref.model_copy()
            copied += 1
        if cache_track.init_local_name and not track.init_local_name:
            init_src = src_dir / cache_track.init_local_name
            if init_src.exists():
                shutil.copy2(init_src, dst_dir / cache_track.init_local_name)
                track.init_local_name = cache_track.init_local_name
        if track.template is None:
            track.template = cache_track.template
        store.save_segments(session.id, kind, segs)
        store.write_local_playlist(session, kind, segs)
    store.save(session)
    if copied:
        log.info('Timeshift-Cache: %d Segmente in Session %s übernommen', copied, session.id)
    return copied
