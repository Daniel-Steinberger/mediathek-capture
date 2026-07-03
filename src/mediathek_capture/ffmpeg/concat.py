"""Zusammenbau einer Session aus dem Segment-Cache zu einer Video-Datei.

Pro Spur wird die lokale VOD-m3u8 als Input verwendet, das behandelt
MPEG-TS und fMP4 (mit Init-Segment) einheitlich und remuxt ohne Re-Encoding.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from ..models import RecordingSession
from ..recorder.session import SessionStore
from .runner import run_ffmpeg

log = logging.getLogger(__name__)

HLS_INPUT_OPTS = [
    "-allowed_extensions", "ALL",
    "-protocol_whitelist", "file,crypto,data",
]


def _estimated_duration(store: SessionStore, session: RecordingSession) -> float:
    total = 0.0
    for kind, _ in session.tracks[:1]:
        segs = store.load_segments(session.id, kind)
        total = sum(s.duration or 0 for s in segs.values() if s.state == "done")
    return total


async def build_preview(
    session: RecordingSession,
    store: SessionStore,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    """Remuxt den aktuellen Segment-Stand zu preview.mkv (für Player/Schnitt)."""
    return await export_session(
        session, store, store.path(session.id) / "preview.mkv", on_progress
    )


async def export_session(
    session: RecordingSession,
    store: SessionStore,
    out_path: Path | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    session_dir = store.path(session.id)
    if out_path is None:
        safe_title = session.title.replace("/", "-").replace(" ", "_") or session.id
        out_path = session_dir / "export" / f"{safe_title}.mkv"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    playlists: dict[str, Path] = {}
    for kind, _ in session.tracks:
        segs = store.load_segments(session.id, kind)
        if not any(s.state == "done" for s in segs.values()):
            raise RuntimeError(f"Spur {kind}: keine geladenen Segmente")
        playlists[kind] = store.write_local_playlist(session, kind, segs)

    args: list[str] = []
    if "video" in playlists and "audio" in playlists:
        args += [*HLS_INPUT_OPTS, "-i", str(playlists["video"])]
        args += [*HLS_INPUT_OPTS, "-i", str(playlists["audio"])]
        args += ["-map", "0:v", "-map", "1:a"]
    else:
        only = next(iter(playlists.values()))
        args += [*HLS_INPUT_OPTS, "-i", str(only), "-map", "0"]
    args += ["-c", "copy", str(out_path)]

    duration = _estimated_duration(store, session)
    log.info("Baue %s (%0.f s Material)", out_path.name, duration)
    await run_ffmpeg(args, on_progress, duration or None)
    return out_path
