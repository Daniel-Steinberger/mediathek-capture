"""Aufnahmen nachträglich erweitern: vorne (per Probing) und hinten.

Da die Aufnahme segmentbasiert im Cache liegt, ist Erweitern nur das Laden
zusätzlicher Segmentnummern über das erkannte Namensschema, vorne begrenzt
durch das älteste noch auf dem CDN liegende Segment (binäre Suche).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Callable

import httpx

from ..config import AppConfig
from ..hls.downloader import SegmentDownloader
from ..models import RecordingSession, SegmentRef, TrackState
from ..net import ConnectivityMonitor
from ..probing.prober import Prober
from .session import SessionStore, local_name_for

log = logging.getLogger(__name__)


class ExtendError(Exception):
    pass


async def _download_range(
    session: RecordingSession,
    store: SessionStore,
    downloader: SegmentDownloader,
    kind: str,
    track: TrackState,
    ns: list[int],
    on_progress: Callable[[str, int, int], None] | None = None,
) -> tuple[int, int]:
    """Lädt die Segmentnummern ``ns`` einer Spur. Gibt (geladen, fehlend) zurück."""
    assert track.template is not None
    segs = store.load_segments(session.id, kind)
    seg_dir = store.segment_dir(session.id, kind)
    todo = []
    for n in ns:
        existing = segs.get(n)
        if existing is not None and existing.state == 'done':
            continue
        url = track.template.url_for(n)
        segs[n] = SegmentRef(
            n=n,
            url=url,
            local_name=local_name_for(n, url),
            duration=track.template.seg_duration,
            wall_time=track.template.time_for(n),
        )
        todo.append(segs[n])

    added = missing = 0

    async def one(ref: SegmentRef) -> None:
        nonlocal added, missing
        state, size = await downloader.download(ref.url, seg_dir / ref.local_name)
        if state == 'done':
            ref.state, ref.size = 'done', size
            added += 1
        else:
            ref.state = 'missing'
            missing += 1
        if on_progress:
            on_progress(kind, added + missing, len(todo))

    await asyncio.gather(*(one(ref) for ref in todo))
    store.save_segments(session.id, kind, segs)
    store.write_local_playlist(session, kind, segs)
    return added, missing


def _require_template(session: RecordingSession) -> None:
    for kind, track in session.tracks:
        if track.template is None:
            raise ExtendError(f'Spur {kind}: kein Namensschema erkannt, Erweitern nicht möglich')


async def extend_back(
    session: RecordingSession,
    store: SessionStore,
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    cfg: AppConfig,
    seconds: float | None = None,
    to_time: datetime | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> dict[str, tuple[int, int]]:
    """Verlängert die Aufnahme nach vorn (in die Vergangenheit).

    Ziel ist ``to_time`` oder ``jetziger Anfang - seconds``. Per Probing wird
    ermittelt, wie weit das CDN tatsächlich zurückreicht; geladen wird ab
    max(Ziel, ältestes verfügbares Segment).
    """
    _require_template(session)
    downloader = SegmentDownloader(client, monitor, per_host=cfg.downloads_per_host)
    results: dict[str, tuple[int, int]] = {}

    for kind, track in session.tracks:
        tpl = track.template
        assert tpl is not None
        segs = store.load_segments(session.id, kind)
        if not segs:
            raise ExtendError(f'Spur {kind}: noch keine Segmente aufgezeichnet')
        current_min = min(segs)

        if to_time is not None:
            target_n = tpl.n_for(to_time)
            if target_n is None:
                raise ExtendError(f'Spur {kind}: kein Zeitanker, Zeitangabe nicht möglich')
        else:
            assert seconds is not None
            target_n = current_min - int(seconds / tpl.seg_duration)
        target_n = max(0, target_n)
        if target_n >= current_min:
            results[kind] = (0, 0)
            continue

        prober = Prober(
            tpl,
            client,
            monitor,
            concurrency=cfg.probe_concurrency,
            window_k=cfg.probe_window_k,
        )
        lookback_budget = (current_min - target_n + 10) * tpl.seg_duration
        probe = await prober.find_oldest(
            current_min, min(lookback_budget, cfg.probe_max_lookback_s)
        )
        start_n = max(target_n, probe.oldest_n)
        if start_n >= current_min:
            log.info('[%s] CDN reicht nicht weiter zurück (ältestes n=%d)', kind, probe.oldest_n)
            results[kind] = (0, 0)
            continue
        if start_n > target_n:
            log.warning(
                '[%s] Gewünschter Start nicht mehr verfügbar; frühestes Segment: n=%d (%s)',
                kind,
                start_n,
                tpl.time_for(start_n),
            )
        results[kind] = await _download_range(
            session,
            store,
            downloader,
            kind,
            track,
            list(range(start_n, current_min)),
            on_progress,
        )

    store.save(session)
    return results


async def extend_forward(
    session: RecordingSession,
    store: SessionStore,
    client: httpx.AsyncClient,
    monitor: ConnectivityMonitor,
    cfg: AppConfig,
    seconds: float,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> dict[str, tuple[int, int]]:
    """Hängt hinten Segmente an (bereits gesendetes Material vom CDN)."""
    _require_template(session)
    downloader = SegmentDownloader(client, monitor, per_host=cfg.downloads_per_host)
    results: dict[str, tuple[int, int]] = {}

    for kind, track in session.tracks:
        tpl = track.template
        assert tpl is not None
        segs = store.load_segments(session.id, kind)
        if not segs:
            raise ExtendError(f'Spur {kind}: noch keine Segmente aufgezeichnet')
        current_max = max(segs)
        count = int(seconds / tpl.seg_duration)
        # Nicht in die Zukunft laden: Segmente müssen bereits gesendet sein
        now_n = tpl.n_for(datetime.now().astimezone() - timedelta(seconds=tpl.seg_duration * 2))
        end_n = current_max + count
        if now_n is not None:
            end_n = min(end_n, now_n)
        if end_n <= current_max:
            results[kind] = (0, 0)
            continue
        results[kind] = await _download_range(
            session,
            store,
            downloader,
            kind,
            track,
            list(range(current_max + 1, end_n + 1)),
            on_progress,
        )

    store.save(session)
    return results
