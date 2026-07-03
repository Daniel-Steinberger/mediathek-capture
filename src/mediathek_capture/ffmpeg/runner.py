"""Asynchrone ffmpeg-/ffprobe-Ausführung mit Fortschritts-Parsing."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Callable

log = logging.getLogger(__name__)


class FfmpegError(RuntimeError):
    def __init__(self, returncode: int, stderr_tail: str) -> None:
        super().__init__(f'ffmpeg exit {returncode}:\n{stderr_tail}')
        self.returncode = returncode
        self.stderr_tail = stderr_tail


async def run_ffmpeg(
    args: list[str],
    on_progress: Callable[[float], None] | None = None,
    duration_hint_s: float | None = None,
) -> None:
    """Führt ffmpeg aus; on_progress erhält Werte 0..1 (bei duration_hint_s)."""
    cmd = ['ffmpeg', '-hide_banner', '-y', '-nostats', '-progress', 'pipe:1', *args]
    log.debug('ffmpeg: %s', ' '.join(cmd))
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def read_progress() -> None:
        assert proc.stdout
        async for raw in proc.stdout:
            line = raw.decode('utf-8', 'replace').strip()
            if line.startswith('out_time_us=') and on_progress and duration_hint_s:
                try:
                    t = int(line.split('=', 1)[1]) / 1_000_000
                    on_progress(min(1.0, t / duration_hint_s))
                except ValueError:
                    pass

    assert proc.stderr is not None  # PIPE wurde oben gesetzt
    stderr_data, _ = await asyncio.gather(proc.stderr.read(), read_progress())
    rc = await proc.wait()
    if rc != 0:
        tail = stderr_data.decode('utf-8', 'replace')[-2000:]
        raise FfmpegError(rc, tail)
    if on_progress:
        on_progress(1.0)


async def ffprobe_json(path: str, *extra: str) -> dict:
    cmd = [
        'ffprobe',
        '-v',
        'error',
        '-of',
        'json',
        '-show_format',
        '-show_streams',
        *extra,
        path,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise FfmpegError(proc.returncode or 1, err.decode('utf-8', 'replace')[-2000:])
    return json.loads(out.decode('utf-8'))


async def duration_of(path: str) -> float:
    info = await ffprobe_json(path)
    return float(info['format']['duration'])


async def keyframe_times(path: str) -> list[float]:
    """PTS-Zeiten aller Video-Keyframes (für Keyframe-Snap beim Schneiden)."""
    cmd = [
        'ffprobe',
        '-v',
        'error',
        '-select_streams',
        'v:0',
        '-skip_frame',
        'nokey',
        '-show_entries',
        'frame=pts_time',
        '-of',
        'csv=p=0',
        path,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise FfmpegError(proc.returncode or 1, err.decode('utf-8', 'replace')[-2000:])
    times = []
    for line in out.decode().splitlines():
        line = line.strip().rstrip(',')
        if line:
            try:
                times.append(float(line))
            except ValueError:
                pass
    return sorted(times)
