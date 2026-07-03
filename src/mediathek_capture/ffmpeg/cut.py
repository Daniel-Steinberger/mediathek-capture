"""Zuschneiden: verlustfreier Keyframe-Cut und framegenauer Smart-Cut.

Wichtig: Bei Matroska landet ein Input-Seek (-ss vor -i) auf dem Cue-Punkt
VOR dem Ziel; mit Stream-Copy entstehen dadurch Überlänge und A/V-Versatz.
Deshalb wird hier mit Output-Seeking geschnitten (-ss/-to nach -i): beim
Copy-Schnitt wird nur demuxt (schnell) und paketgenau ab dem Ziel kopiert;
bei den re-encodierten Randstücken kommt ein Input-Seek auf einen Keyframe
davor plus akkurater Output-Trim zum Einsatz.
"""

from __future__ import annotations

import logging
import tempfile
from bisect import bisect_right
from pathlib import Path
from typing import Callable

from .runner import FfmpegError, ffprobe_json, keyframe_times, run_ffmpeg

log = logging.getLogger(__name__)

SMART_CUT_CODECS = {'h264', 'hevc'}


def snap_points(keyframes: list[float], start_s: float, end_s: float) -> tuple[float, float]:
    """Tatsächliche Schnittpunkte eines Keyframe-Cuts (Start snappt auf den
    Keyframe davor)."""
    if not keyframes:
        return start_s, end_s
    i = bisect_right(keyframes, start_s) - 1
    return keyframes[max(0, i)], end_s


async def keyframe_cut(
    src: Path,
    dst: Path,
    start_s: float,
    end_s: float,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    """Verlustfreier Schnitt (-c copy); Start snappt auf den Keyframe davor.

    Output-Seeking: die Datei wird bis zum Ziel nur demuxt (kein Decoding).
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = [
        '-i',
        str(src),
        '-ss',
        f'{start_s:.3f}',
        '-to',
        f'{end_s:.3f}',
        '-c',
        'copy',
        '-avoid_negative_ts',
        'make_zero',
        str(dst),
    ]
    await run_ffmpeg(args, on_progress, end_s - start_s)
    return dst


async def _video_codec(src: Path) -> tuple[str, dict]:
    info = await ffprobe_json(str(src))
    for stream in info.get('streams', []):
        if stream.get('codec_type') == 'video':
            return stream.get('codec_name', ''), stream
    return '', {}


# von libx264 akzeptierte Profilnamen; ffprobe liefert z.B. "Constrained
# Baseline" oder "High 4:2:2", die normalisiert werden müssen
X264_PROFILES = {'baseline', 'main', 'high', 'high10', 'high422', 'high444'}


def _x264_profile(raw: str) -> str | None:
    name = raw.lower().replace(' ', '').replace(':', '')
    if name.startswith('constrained'):
        name = name.removeprefix('constrained')
    return name if name in X264_PROFILES else None


def _encoder_args(codec: str, vstream: dict) -> list[str]:
    """Encoder-Parameter für Randstücke, dem Original angenähert. Audio wird
    an den Rändern mit-encodiert (AAC), da Audio-Copy beim Seeken in
    Matroska zu Versatz führt."""
    encoder = 'libx264' if codec == 'h264' else 'libx265'
    args = ['-c:v', encoder, '-crf', '18', '-preset', 'veryfast']
    if vstream.get('pix_fmt'):
        args += ['-pix_fmt', vstream['pix_fmt']]
    if codec == 'h264' and vstream.get('profile'):
        profile = _x264_profile(str(vstream['profile']))
        if profile:
            args += ['-profile:v', profile]
    args += ['-c:a', 'aac', '-b:a', '192k']
    return args


async def _encode_piece(
    src: Path,
    dst: Path,
    piece_start: float,
    piece_end: float,
    keyframes: list[float],
    enc_args: list[str],
) -> None:
    """Randstück framegenau re-encodieren.

    Schneller Input-Seek auf einen Keyframe vor dem Ziel (eine Position
    Sicherheitsabstand wegen Matroska-Cues), dann akkurater Output-Trim.
    """
    idx = bisect_right(keyframes, piece_start) - 1
    idx = max(0, idx - 1)
    t0 = keyframes[idx] if keyframes else 0.0
    args = [
        '-ss',
        f'{t0:.3f}',
        '-i',
        str(src),
        '-ss',
        f'{piece_start - t0:.3f}',
        '-t',
        f'{piece_end - piece_start:.3f}',
        *enc_args,
        str(dst),
    ]
    await run_ffmpeg(args)


async def smart_cut(
    src: Path,
    dst: Path,
    start_s: float,
    end_s: float,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    """Framegenauer Schnitt: nur Kopf und Schwanz werden re-encodiert,
    der Mittelteil (Keyframe zu Keyframe) wird kopiert, dann concat."""
    codec, vstream = await _video_codec(src)
    if codec not in SMART_CUT_CODECS:
        raise FfmpegError(1, f'Smart-Cut nur für h264/hevc (gefunden: {codec or "unbekannt"})')

    kfs = await keyframe_times(str(src))
    enc_args = _encoder_args(codec, vstream)
    inner = [t for t in kfs if start_s < t < end_s]
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not inner:
        # Kein Keyframe im Bereich: alles re-encodieren
        await _encode_piece(src, dst, start_s, end_s, kfs, enc_args)
        return dst

    kf1, kf2 = inner[0], inner[-1]

    with tempfile.TemporaryDirectory(prefix='smartcut-', dir=dst.parent) as tmp:
        tmpdir = Path(tmp)
        parts: list[Path] = []

        if kf1 - start_s > 0.01:
            head = tmpdir / 'head.mkv'
            await _encode_piece(src, head, start_s, kf1, kfs, enc_args)
            parts.append(head)

        mid = tmpdir / 'mid.mkv'
        await run_ffmpeg(
            [
                '-i',
                str(src),
                '-ss',
                f'{kf1:.3f}',
                '-to',
                f'{kf2:.3f}',
                '-c',
                'copy',
                '-avoid_negative_ts',
                'make_zero',
                str(mid),
            ]
        )
        parts.append(mid)

        if end_s - kf2 > 0.01:
            tail = tmpdir / 'tail.mkv'
            await _encode_piece(src, tail, kf2, end_s, kfs, enc_args)
            parts.append(tail)

        concat_list = tmpdir / 'concat.txt'
        concat_list.write_text(''.join(f"file '{p.as_posix()}'\n" for p in parts), encoding='utf-8')
        await run_ffmpeg(
            [
                '-f',
                'concat',
                '-safe',
                '0',
                '-i',
                str(concat_list),
                '-c',
                'copy',
                str(dst),
            ],
            on_progress,
            end_s - start_s,
        )
    return dst
