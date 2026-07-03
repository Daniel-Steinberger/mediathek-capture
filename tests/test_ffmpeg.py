"""Integrationstests der ffmpeg-Wrapper mit echten Mini-Videos.

Alle Fixtures erzeugen winzige Testclips (128x72, ultrafast) über lavfi,
damit die Suite schnell bleibt und ohne Netzwerk auskommt.
"""

import pytest

from mediathek_capture.ffmpeg.concat import build_preview, export_session
from mediathek_capture.ffmpeg.cut import (
    _encoder_args,
    _video_codec,
    keyframe_cut,
    smart_cut,
    snap_points,
)
from mediathek_capture.ffmpeg.runner import (
    FfmpegError,
    duration_of,
    ffprobe_json,
    keyframe_times,
    run_ffmpeg,
)
from mediathek_capture.models import Rendition, SegmentRef
from mediathek_capture.recorder.session import SessionStore
from tests.conftest import _run


def make_media_session(store: SessionStore, channel, segment_files, audio=True):
    """Session, deren Segment-Cache aus den echten Mini-Segmenten besteht."""
    video = Rendition(kind='video' if audio else 'muxed', playlist_url='v.m3u8')
    audio_r = Rendition(kind='audio', playlist_url='a.m3u8') if audio else None
    session = store.create(channel, 'Medientest', channel.master_url, video, audio_r)
    for kind in ('video', 'audio') if audio else ('video',):
        segs = {}
        for i, src in enumerate(segment_files[kind]):
            local = f'{i:010d}{src.suffix}'
            (store.segment_dir(session.id, kind) / local).write_bytes(src.read_bytes())
            segs[i] = SegmentRef(
                n=i,
                url=f'https://x/{src.name}',
                local_name=local,
                duration=1.0,
                state='done',
            )
        store.save_segments(session.id, kind, segs)
    return session


class TestRunner:
    async def test_run_ffmpeg_with_progress(self, mini_video, tmp_path):
        progress = []
        await run_ffmpeg(
            ['-i', str(mini_video), '-c', 'copy', str(tmp_path / 'copy.mkv')],
            on_progress=progress.append,
            duration_hint_s=6.0,
        )
        assert progress and progress[-1] == 1.0

    async def test_run_ffmpeg_error_collects_stderr(self, tmp_path):
        with pytest.raises(FfmpegError) as exc:
            await run_ffmpeg(['-i', str(tmp_path / 'fehlt.mkv'), str(tmp_path / 'o.mkv')])
        assert exc.value.returncode != 0
        assert 'fehlt.mkv' in exc.value.stderr_tail

    async def test_progress_ignores_bad_lines(self, mini_video, tmp_path, monkeypatch):
        # out_time_us=N/A (z.B. bei reinen Copy-Läufen) darf nicht crashen
        await run_ffmpeg(
            ['-i', str(mini_video), '-t', '0.5', '-c', 'copy', str(tmp_path / 'c.mkv')],
            on_progress=lambda p: None,
            duration_hint_s=0.5,
        )

    async def test_ffprobe_json_and_duration(self, mini_video):
        info = await ffprobe_json(str(mini_video))
        codecs = {s['codec_type'] for s in info['streams']}
        assert codecs == {'video', 'audio'}
        assert 5.5 < await duration_of(str(mini_video)) < 6.5

    async def test_ffprobe_error(self, tmp_path):
        with pytest.raises(FfmpegError):
            await ffprobe_json(str(tmp_path / 'fehlt.mkv'))

    async def test_keyframe_times(self, mini_video):
        kfs = await keyframe_times(str(mini_video))
        assert len(kfs) >= 10  # alle ~0.5 s bei 6 s Laufzeit
        assert kfs == sorted(kfs)
        assert kfs[0] == 0.0

    async def test_keyframe_times_error(self, tmp_path):
        with pytest.raises(FfmpegError):
            await keyframe_times(str(tmp_path / 'fehlt.mkv'))


class TestConcat:
    async def test_export_separate_tracks(self, store, channel, segment_files):
        session = make_media_session(store, channel, segment_files)
        out = await export_session(session, store)
        info = await ffprobe_json(str(out))
        assert {s['codec_type'] for s in info['streams']} == {'video', 'audio'}
        assert 3.5 < await duration_of(str(out)) < 4.6

    async def test_export_muxed_single_track(self, store, channel, segment_files):
        session = make_media_session(store, channel, segment_files, audio=False)
        out = await export_session(session, store, out_path=store.path(session.id) / 'x.mkv')
        assert 3.5 < await duration_of(str(out)) < 4.6

    async def test_export_without_segments_fails(self, store, channel):
        video = Rendition(kind='muxed', playlist_url='v.m3u8')
        session = store.create(channel, 'Leer', channel.master_url, video, None)
        with pytest.raises(RuntimeError, match='keine geladenen Segmente'):
            await export_session(session, store)

    async def test_build_preview(self, store, channel, segment_files):
        session = make_media_session(store, channel, segment_files)
        out = await build_preview(session, store)
        assert out.name == 'preview.mkv'
        assert out.exists()


class TestCutHelpers:
    def test_snap_points(self):
        kfs = [0.0, 2.0, 4.0, 6.0]
        assert snap_points(kfs, 3.0, 5.5) == (2.0, 5.5)
        assert snap_points(kfs, 0.0, 5.0) == (0.0, 5.0)
        assert snap_points([], 3.0, 5.0) == (3.0, 5.0)

    def test_encoder_args_h264_with_profile(self):
        args = _encoder_args('h264', {'pix_fmt': 'yuv420p', 'profile': 'High 10'})
        assert 'libx264' in args
        assert '-pix_fmt' in args
        assert 'high10' in args

    def test_encoder_args_normalizes_constrained_and_colons(self):
        args = _encoder_args('h264', {'profile': 'Constrained Baseline'})
        assert 'baseline' in args
        args = _encoder_args('h264', {'profile': 'High 4:2:2'})
        assert 'high422' in args

    def test_encoder_args_skips_unknown_profile(self):
        args = _encoder_args('h264', {'profile': 'Extended Fancy'})
        assert '-profile:v' not in args

    def test_encoder_args_hevc(self):
        args = _encoder_args('hevc', {})
        assert 'libx265' in args
        assert '-profile:v' not in args

    async def test_video_codec_detection(self, mini_video, tmp_path):
        codec, stream = await _video_codec(mini_video)
        assert codec == 'h264'
        assert stream['pix_fmt'] == 'yuv420p'
        # Datei ohne Videospur
        audio_only = tmp_path / 'nur_ton.mka'
        _run(
            [
                'ffmpeg',
                '-hide_banner',
                '-loglevel',
                'error',
                '-y',
                '-f',
                'lavfi',
                '-i',
                'sine=duration=1',
                str(audio_only),
            ]
        )
        codec, stream = await _video_codec(audio_only)
        assert codec == '' and stream == {}


class TestKeyframeCut:
    async def test_cut_duration(self, mini_video, tmp_path):
        out = await keyframe_cut(mini_video, tmp_path / 'kf.mkv', 1.0, 4.0)
        assert 2.7 < await duration_of(str(out)) < 3.3

    async def test_progress_callback(self, mini_video, tmp_path):
        progress = []
        await keyframe_cut(mini_video, tmp_path / 'kf.mkv', 0.0, 2.0, progress.append)
        assert progress[-1] == 1.0


class TestSmartCut:
    async def test_frame_accurate_cut(self, mini_video, tmp_path):
        out = await smart_cut(mini_video, tmp_path / 'sc.mkv', 1.25, 4.75)
        assert 3.3 < await duration_of(str(out)) < 3.8

    async def test_cut_on_keyframes_skips_reencode(self, mini_video, tmp_path):
        # 1.0 und 4.0 sind Keyframes -> weder Kopf noch Schwanz nötig
        out = await smart_cut(mini_video, tmp_path / 'sc.mkv', 1.0, 4.0)
        assert 2.7 < await duration_of(str(out)) < 3.3

    async def test_range_without_inner_keyframe_reencodes_all(self, mini_video, tmp_path):
        out = await smart_cut(mini_video, tmp_path / 'sc.mkv', 1.05, 1.45)
        assert 0.3 < await duration_of(str(out)) < 0.6

    async def test_non_h264_rejected(self, mini_mpeg4, tmp_path):
        with pytest.raises(FfmpegError, match='mpeg4'):
            await smart_cut(mini_mpeg4, tmp_path / 'sc.mkv', 0.2, 1.5)

    async def test_progress_callback(self, mini_video, tmp_path):
        progress = []
        await smart_cut(mini_video, tmp_path / 'sc.mkv', 1.25, 4.75, progress.append)
        assert progress and progress[-1] == 1.0


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    """Ersetzt ffmpeg/ffprobe durch Skripte mit präparierter Ausgabe."""

    def install(name: str, script: str) -> None:
        exe = tmp_path / name
        exe.write_text(f'#!/bin/sh\n{script}\n')
        exe.chmod(0o755)
        monkeypatch.setenv('PATH', str(tmp_path), prepend=':')

    return install


class TestParserRobustness:
    async def test_progress_line_with_na_is_ignored(self, fake_bin):
        fake_bin('ffmpeg', 'echo "out_time_us=N/A"; echo "out_time_us=500000"')
        progress = []
        await run_ffmpeg(
            ['-i', 'egal', 'raus.mkv'], on_progress=progress.append, duration_hint_s=1.0
        )
        assert 0.5 in progress  # N/A übersprungen, gültige Zeile verarbeitet

    async def test_keyframe_output_with_junk_lines(self, fake_bin):
        fake_bin('ffprobe', 'printf "0.0,\\n\\nkaputt\\n1.5,\\n"')
        kfs = await keyframe_times('egal.mkv')
        assert kfs == [0.0, 1.5]


class TestSmartCutEdgeSkips:
    async def test_start_end_near_keyframes_skip_head_and_tail(self, mini_video, tmp_path):
        """Liegen In/Out quasi auf Keyframes, entfallen die Re-Encode-Ränder."""
        out = await smart_cut(mini_video, tmp_path / 'sc.mkv', 0.995, 4.005)
        assert 2.7 < await duration_of(str(out)) < 3.4
