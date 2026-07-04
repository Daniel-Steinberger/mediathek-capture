"""Aufnahme mit Startpunkt in der Vergangenheit.

Zwei Fälle, abgeleitet aus target_start/target_end der Session:

- Ende offen oder in der Zukunft: LiveRecorder ab jetzt; nach dem Ende wird
  der fehlende Anfang per Probing rückwirkend geladen (identisch zur
  Spätstart-Logik der Timer). Backfill parallel zur laufenden Aufnahme ist
  bewusst NICHT umgesetzt: der Recorder persistiert seine Segmentliste
  periodisch als Ganzes und würde parallel ergänzte Alt-Segmente
  überschreiben.
- Ende bereits vorbei (rein historisch): kein LiveRecorder; Segmente werden
  direkt über das erkannte Namensschema geladen, vorne per Probing auf das
  älteste noch verfügbare Segment geklemmt.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

import httpx

from ..config import AppConfig
from ..hls.downloader import SegmentDownloader
from ..hls.playlist import load_media
from ..models import RecordingSession
from ..net import ConnectivityMonitor
from ..probing.prober import Prober
from ..probing.schema import SchemaNotRecognized, detect_template
from .extend import ExtendError, download_range, extend_back
from .live import LiveRecorder, ProgressCallback
from .session import SessionStore, segment_ext

log = logging.getLogger(__name__)

MakeRecorder = Callable[[RecordingSession], LiveRecorder]


async def record_from_past(
    session: RecordingSession,
    store: SessionStore,
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    cfg: AppConfig,
    make_recorder: MakeRecorder | None = None,
    on_progress: ProgressCallback | None = None,
) -> RecordingSession:
    """Zeichnet eine Session mit target_start in der Vergangenheit auf.

    ``make_recorder`` erlaubt dem Aufrufer (GUI), den LiveRecorder mit
    Progress-Signalen und Registry-Einträgen zu versehen.
    """
    start = session.target_start
    assert start is not None, 'record_from_past braucht target_start'
    end = session.target_end
    now = datetime.now().astimezone()

    if end is not None and end <= now:
        await _record_past_range(session, store, client, monitor, cfg, start, end, on_progress)
        return session

    recorder = (
        make_recorder(session)
        if make_recorder
        else LiveRecorder(session, store, client, monitor, cfg, on_progress=on_progress)
    )
    await recorder.run()
    try:
        await extend_back(session, store, client, monitor, cfg, to_time=start)
    except ExtendError as e:
        log.warning('Rückwirkender Anfang nicht ladbar: %s', e)
    return session


async def _record_past_range(
    session: RecordingSession,
    store: SessionStore,
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    cfg: AppConfig,
    start: datetime,
    end: datetime,
    on_progress: ProgressCallback | None,
) -> None:
    """Rein historischer Download: Segmente zwischen start und end laden."""
    downloader = SegmentDownloader(client, monitor, per_host=cfg.downloads_per_host)

    for kind, track in session.tracks:
        media = await load_media(client, monitor, track.rendition.playlist_url)
        try:
            track.template = detect_template(media)
        except SchemaNotRecognized as e:
            raise ExtendError(f'Spur {kind}: kein Namensschema erkannt ({e})') from e
        store.save(session)
        tpl = track.template

        start_n = tpl.n_for(start)
        end_n = tpl.n_for(end)
        if start_n is None or end_n is None:
            raise ExtendError(f'Spur {kind}: kein Zeitanker, historische Aufnahme nicht möglich')
        end_n -= 1  # das Segment, das an ``end`` beginnt, gehört nicht mehr dazu
        start_n = max(0, start_n)

        if start_n < media.media_sequence:
            # Vor dem Playlist-Fenster: per Probing auf das Verfügbare klemmen
            prober = Prober(
                tpl,
                client,
                monitor,
                concurrency=cfg.probe_concurrency,
                window_k=cfg.probe_window_k,
            )
            budget = (media.media_sequence - start_n + 10) * tpl.seg_duration
            probe = await prober.find_oldest(
                media.media_sequence, min(budget, cfg.probe_max_lookback_s)
            )
            if probe.oldest_n > start_n:
                log.warning(
                    '[%s] Gewünschter Start nicht mehr verfügbar; frühestes Segment: n=%d (%s)',
                    kind,
                    probe.oldest_n,
                    tpl.time_for(probe.oldest_n),
                )
            start_n = max(start_n, probe.oldest_n)
        if end_n < start_n:
            raise ExtendError(f'Spur {kind}: Zeitraum nicht mehr auf dem CDN verfügbar')

        if media.init_url and not track.init_local_name:
            name = 'init' + segment_ext(media.init_url)
            state, _ = await downloader.download(
                media.init_url, store.segment_dir(session.id, kind) / name
            )
            if state == 'done':
                track.init_local_name = name
                store.save(session)

        await download_range(
            session,
            store,
            downloader,
            kind,
            track,
            list(range(start_n, end_n + 1)),
            on_progress,
        )

    incomplete = any(
        any(s.state == 'missing' for s in store.load_segments(session.id, kind).values())
        for kind, _ in session.tracks
    )
    session.status = 'partial' if incomplete else 'complete'
    store.save(session)
