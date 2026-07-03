"""Live-Aufnahme: Playlist-Polling, Segment-Downloads, Offline-Backfill.

Der LiveRecorder pollt die Media-Playlists der gewählten Renditions und lädt
alle neuen Segmente in den Session-Cache. Fällt das Netz aus, pausieren die
Downloads (ConnectivityMonitor), nach der Wiederverbindung werden Segmente,
die inzwischen aus dem Playlist-Fenster gerutscht sind, anhand des erkannten
Namensschemas direkt per Nummer nachgeladen (Backfill), so dass die Aufnahme
lückenlos bleibt.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx

from ..config import AppConfig
from ..hls.downloader import SegmentDownloader
from ..hls.playlist import MediaPlaylistInfo, load_media
from ..models import RecordingSession, SegmentRef, TrackState
from ..net import ConnectivityMonitor
from ..probing.schema import SchemaNotRecognized, detect_template
from .session import SessionStore, local_name_for, segment_ext

log = logging.getLogger(__name__)

ProgressCallback = Callable[[str, int, int], None]  # (kind, done, total)


class LiveRecorder:
    def __init__(
        self,
        session: RecordingSession,
        store: SessionStore,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        cfg: AppConfig,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        self.session = session
        self.store = store
        self.client = client
        self.monitor = monitor
        self.cfg = cfg
        self.stop_event = asyncio.Event()
        self._downloader = SegmentDownloader(client, monitor, per_host=cfg.downloads_per_host)
        self._on_progress = on_progress or (lambda *a: None)

    def stop(self) -> None:
        self.stop_event.set()

    async def run(self, duration_s: float | None = None) -> RecordingSession:
        """Zeichnet auf, bis stop()/Dauer/target_end erreicht ist."""
        deadline_task = None
        stop_at = self._stop_time(duration_s)
        if stop_at is not None:
            delay = max(0.0, (stop_at - datetime.now().astimezone()).total_seconds())
            deadline_task = asyncio.create_task(self._stop_after(delay))

        self.session.status = 'recording'
        self.store.save(self.session)
        try:
            await asyncio.gather(
                *(self._record_track(kind, track) for kind, track in self.session.tracks)
            )
        finally:
            if deadline_task:
                deadline_task.cancel()
            self._finalize()
        return self.session

    def _stop_time(self, duration_s: float | None) -> datetime | None:
        if duration_s is not None:
            return datetime.now().astimezone() + timedelta(seconds=duration_s)
        return self.session.target_end

    async def _stop_after(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            log.info('Aufnahmedauer erreicht, stoppe')
            self.stop_event.set()
        except asyncio.CancelledError:
            pass

    def _finalize(self) -> None:
        incomplete = False
        for kind, _ in self.session.tracks:
            segs = self.store.load_segments(self.session.id, kind)
            if any(s.state == 'missing' for s in segs.values()):
                incomplete = True
            self.store.write_local_playlist(self.session, kind, segs)
        self.session.status = 'partial' if incomplete else 'complete'
        self.store.save(self.session)

    # --- pro Spur ---

    async def _record_track(self, kind: str, track: TrackState) -> None:
        segs = self.store.load_segments(self.session.id, kind)  # Resume möglich
        pending: set[asyncio.Task] = set()
        seg_dir = self.store.segment_dir(self.session.id, kind)
        template_failed = False

        while not self.stop_event.is_set():
            try:
                media = await load_media(self.client, self.monitor, track.rendition.playlist_url)
            except httpx.HTTPStatusError as e:
                log.warning('[%s] Playlist-Fehler %s, warte', kind, e.response.status_code)
                await self._sleep_or_stop(5.0)
                continue

            # Schema einmalig erkennen (für Probing/Backfill/Erweitern)
            if track.template is None and not template_failed:
                try:
                    track.template = detect_template(media)
                    log.info('[%s] Namensschema erkannt: %s', kind, track.template.template)
                except SchemaNotRecognized as e:
                    template_failed = True
                    log.warning(
                        '[%s] Kein Namensschema (%s), Backfill/Probing deaktiviert', kind, e
                    )
                self.store.save(self.session)
            elif track.template is not None and media.segments:
                # Token-Query aktuell halten (rotierende CDN-Tokens)
                track.template.query = urlsplit(media.segments[-1].url).query

            # Init-Segment (fMP4) sichern
            if media.init_url and not track.init_local_name:
                name = 'init' + segment_ext(media.init_url)
                state, _ = await self._downloader.download(media.init_url, seg_dir / name)
                if state == 'done':
                    track.init_local_name = name
                    self.store.save(self.session)

            new_refs = self._collect_new_segments(media, track, segs)
            for ref in new_refs:
                segs[ref.n] = ref
                task = asyncio.create_task(self._download_segment(kind, track, seg_dir, ref))
                pending.add(task)
                task.add_done_callback(pending.discard)

            self._persist(kind, segs)
            self._report(kind, segs)

            if media.endlist:
                log.info('[%s] Stream beendet (ENDLIST)', kind)
                break
            await self._sleep_or_stop(max(1.0, media.target_duration / 2))

        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._persist(kind, segs)
        self._report(kind, segs)

    def _collect_new_segments(
        self, media: MediaPlaylistInfo, track: TrackState, segs: dict[int, SegmentRef]
    ) -> list[SegmentRef]:
        # Live-Playlists können ein sehr großes Fenster zeigen (SWR: ~2 h).
        # Beim ersten Abruf nur ab Aufnahmestart (bzw. target_start) nehmen -
        # weiter zurück reicht später "extend --back" (Probing). Danach gilt
        # die kleinste bekannte Nummer als Untergrenze, damit ältere
        # Fenster-Segmente nicht doch noch eingesammelt werden.
        cutoff = floor_n = None
        if segs:
            floor_n = min(segs)
        else:
            cutoff = self.session.target_start or self.session.created_at

        new: list[SegmentRef] = []
        playlist_ns: list[int] = []
        last_idx = len(media.segments) - 1
        for idx, seg in enumerate(media.segments):
            # MEDIA-SEQUENCE ist die monotone Nummer, auch bei Sendern,
            # deren Dateinamen-Zähler umlaufen (z.B. SWR alle 2000 Segmente)
            n = media.media_sequence + idx
            if floor_n is not None and n < floor_n:
                continue
            if cutoff is not None:
                if seg.program_date_time is not None:
                    seg_end = seg.program_date_time + timedelta(seconds=seg.duration)
                    if seg_end <= cutoff:
                        continue
                elif idx < last_idx - 2:
                    continue  # ohne Zeitstempel: nur die letzten 3 Segmente
            playlist_ns.append(n)
            if n in segs:
                continue
            new.append(
                SegmentRef(
                    n=n,
                    url=seg.url,
                    local_name=local_name_for(n, seg.url),
                    duration=seg.duration,
                    wall_time=seg.program_date_time,
                    discontinuity=seg.discontinuity,
                )
            )

        # Backfill: Lücke zwischen bisher bekanntem Stand und Playlist-Fenster
        # (z.B. nach Netzausfall) über das Template schließen
        if track.template is not None and segs and playlist_ns:
            known_max = max(segs)
            window_min = min(playlist_ns)
            # alle n im Bereich sind neu: known_max ist bereits max(segs)
            for n in range(known_max + 1, window_min):
                url = track.template.url_for(n)
                new.append(
                    SegmentRef(
                        n=n,
                        url=url,
                        local_name=local_name_for(n, url),
                        duration=track.template.seg_duration,
                        wall_time=track.template.time_for(n),
                    )
                )
            if window_min > known_max + 1:
                log.info(
                    'Backfill: lade %d verpasste Segmente (%d..%d)',
                    window_min - known_max - 1,
                    known_max + 1,
                    window_min - 1,
                )
        return new

    async def _download_segment(
        self, kind: str, track: TrackState, seg_dir: Path, ref: SegmentRef
    ) -> None:
        state, size = await self._downloader.download(ref.url, seg_dir / ref.local_name)
        if state == 'forbidden' and track.template is not None:
            # Token vermutlich rotiert: URL mit aktueller Query neu bauen
            ref.url = track.template.url_for(ref.n)
            state, size = await self._downloader.download(ref.url, seg_dir / ref.local_name)
        if state == 'done':
            ref.state = 'done'
            ref.size = size
        else:
            ref.state = 'missing'
            log.warning('[%s] Segment n=%d nicht ladbar (%s)', kind, ref.n, state)

    def _persist(self, kind: str, segs: dict[int, SegmentRef]) -> None:
        self.store.save_segments(self.session.id, kind, segs)
        self.store.write_local_playlist(self.session, kind, segs)

    def _report(self, kind: str, segs: dict[int, SegmentRef]) -> None:
        done = sum(1 for s in segs.values() if s.state == 'done')
        self._on_progress(kind, done, len(segs))

    async def _sleep_or_stop(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
