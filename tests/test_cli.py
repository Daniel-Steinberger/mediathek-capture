"""Tests der mcap-CLI (typer CliRunner, gemockte Netz-/ffmpeg-Schichten)."""

from datetime import datetime, timedelta, timezone
from typing import ClassVar

import pytest
import typer
from typer.testing import CliRunner

from mediathek_capture import cli
from mediathek_capture.config import AppConfig
from mediathek_capture.models import EpgEntry, Rendition, SegmentRef, SegmentTemplate, UrlField
from mediathek_capture.probing.prober import ProbeResult, ProbeStats
from mediathek_capture.probing.schema import SchemaNotRecognized
from mediathek_capture.recorder.session import SessionStore
from mediathek_capture.scheduler.ntp import NtpStatus
from mediathek_capture.search.mediathekview import VodResult
from tests.conftest import make_fake_power

runner = CliRunner()

T0 = datetime(2026, 7, 3, 12, 0, tzinfo=timezone.utc)


class FakeMaster:
    def __init__(self, with_audio=True, with_video=True):
        self.with_audio = with_audio
        self.with_video = with_video
        self.videos = (
            [
                Rendition(
                    kind='video' if with_audio else 'muxed',
                    resolution='1920x1080',
                    bandwidth=5_000_000,
                    playlist_url='v',
                )
            ]
            if with_video
            else []
        )
        self.audios = (
            [Rendition(kind='audio', language='de', playlist_url='a')] if with_audio else []
        )

    def video_by_quality(self, quality):
        return self.videos[0] if self.videos else None

    def audio_by_language(self, lang):
        return self.audios[0] if self.audios else None


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    """CLI mit isolierter Config/Store und ohne echtes Netz."""
    cfg = AppConfig(recordings_dir=str(tmp_path / 'rec'))
    monkeypatch.setattr(cli, 'load_config', lambda: cfg)
    monkeypatch.setattr(cli, 'cache_dir', lambda: tmp_path / 'cache')
    monkeypatch.setattr(cli, 'create_power_manager', make_fake_power)

    async def fake_load_master(client, monitor, url):
        return FakeMaster()

    monkeypatch.setattr(cli, 'load_master', fake_load_master)
    return cfg


def epg_entry(title='Tagesschau', channel_id='ard', start=None, minutes=15) -> EpgEntry:
    start = start or (datetime.now().astimezone() + timedelta(hours=1))
    return EpgEntry(
        provider='ard',
        channel_id=channel_id,
        title=title,
        start=start,
        end=start + timedelta(minutes=minutes),
        subtitle='Unter',
    )


class FakeEpgCache:
    entries: ClassVar[list[EpgEntry]] = []

    def __init__(self, *a, **kw):
        pass

    def close(self):
        pass

    async def get_day(self, client, monitor, channel, day, force=False):
        return [e for e in self.entries if e.channel_id == channel.id]

    async def get_days(self, client, monitor, channels, days):
        return list(self.entries)


class TestParsers:
    def test_parse_duration_formats(self):
        assert cli.parse_duration('90') == 90
        assert cli.parse_duration('90s') == 90
        assert cli.parse_duration('30m') == 1800
        assert cli.parse_duration('1h30m') == 5400
        assert cli.parse_duration('01:30:00') == 5400
        assert cli.parse_duration('1:30') == 5400

    def test_parse_duration_invalid(self):
        with pytest.raises(typer.BadParameter):
            cli.parse_duration('quatsch')

    def test_parse_time_formats(self):
        t = cli.parse_time('20:15')
        assert (t.hour, t.minute) == (20, 15)
        iso = cli.parse_time('2026-07-05 20:15')
        assert iso.year == 2026


class TestSimpleCommands:
    def test_channels_lists_all(self):
        result = runner.invoke(cli.app, ['channels'])
        assert result.exit_code == 0
        assert 'swr-rp' in result.output
        assert 'kein Livestream' in result.output  # SRF-Einträge

    def test_channels_group_filter(self):
        result = runner.invoke(cli.app, ['channels', '--group', 'ORF'])
        assert 'orf1' in result.output
        assert 'zdf ' not in result.output

    def test_info(self, cli_env):
        result = runner.invoke(cli.app, ['info', 'zdf'])
        assert result.exit_code == 0
        assert '1920x1080' in result.output
        assert 'Audio de' in result.output

    def test_info_muxed_audio_hint(self, cli_env, monkeypatch):
        async def muxed(client, monitor, url):
            return FakeMaster(with_audio=False)

        monkeypatch.setattr(cli, 'load_master', muxed)
        result = runner.invoke(cli.app, ['info', 'zdf'])
        assert 'im Videostream enthalten' in result.output

    def test_info_without_stream(self, cli_env):
        result = runner.invoke(cli.app, ['info', 'srf1'])
        assert result.exit_code == 1

    def test_verbose_flag(self, cli_env):
        result = runner.invoke(cli.app, ['--verbose', 'channels'])
        assert result.exit_code == 0


class TestRecordCommand:
    def test_record_with_export(self, cli_env, monkeypatch):
        calls = {}

        class FakeRecorder:
            def __init__(self, session, *a, on_progress=None, **kw):
                calls['session'] = session
                assert on_progress is not None
                on_progress('video', 1, 2)

            def stop(self):
                pass

            async def run(self, duration_s=None):
                calls['duration'] = duration_s

        async def fake_export(session, store):
            calls['export'] = True
            return store.path(session.id) / 'export' / 'x.mkv'

        monkeypatch.setattr(cli, 'LiveRecorder', FakeRecorder)
        monkeypatch.setattr(cli, 'export_session', fake_export)
        result = runner.invoke(cli.app, ['record', 'zdf', '-d', '90s', '--title', 'CLI-Test'])
        assert result.exit_code == 0, result.output
        assert calls['duration'] == 90
        assert calls['export']

    def test_record_until_and_no_export(self, cli_env, monkeypatch):
        class FakeRecorder:
            def __init__(self, *a, **kw):
                pass

            def stop(self):
                pass

            async def run(self, duration_s=None):
                pass

        monkeypatch.setattr(cli, 'LiveRecorder', FakeRecorder)
        result = runner.invoke(cli.app, ['record', 'zdf', '--until', '23:59', '--no-export'])
        assert result.exit_code == 0, result.output

    def test_record_without_stream(self, cli_env):
        assert runner.invoke(cli.app, ['record', 'srf1']).exit_code == 1

    def test_record_without_rendition(self, cli_env, monkeypatch):
        async def empty(client, monitor, url):
            return FakeMaster(with_video=False, with_audio=False)

        monkeypatch.setattr(cli, 'load_master', empty)
        assert runner.invoke(cli.app, ['record', 'zdf']).exit_code == 1


class TestRecordPastCommand:
    ARGS: ClassVar[list[str]] = [
        'record-past',
        'zdf',
        '--from',
        '2026-07-03 12:00',
        '--to',
        '2026-07-03 13:00',
    ]

    def test_record_past_with_export(self, cli_env, monkeypatch):
        calls = {}

        async def fake_record_from_past(session, store, client, monitor, cfg, on_progress=None):
            assert session.target_start is not None and session.target_end is not None
            assert on_progress is not None
            on_progress('video', 1, 2)
            calls['session'] = session
            return session

        async def fake_export(session, store):
            calls['export'] = True
            return store.path(session.id) / 'export' / 'x.mkv'

        monkeypatch.setattr(cli, 'record_from_past', fake_record_from_past)
        monkeypatch.setattr(cli, 'export_session', fake_export)
        result = runner.invoke(cli.app, [*self.ARGS, '--title', 'Rückblick'])
        assert result.exit_code == 0, result.output
        assert calls['export']
        assert calls['session'].title == 'Rückblick'

    def test_record_past_without_export(self, cli_env, monkeypatch):
        async def fake_record_from_past(session, *a, **kw):
            return session

        monkeypatch.setattr(cli, 'record_from_past', fake_record_from_past)
        result = runner.invoke(cli.app, [*self.ARGS, '--no-export'])
        assert result.exit_code == 0, result.output
        assert 'Export' not in result.output

    def test_record_past_extend_error(self, cli_env, monkeypatch):
        from mediathek_capture.recorder.extend import ExtendError

        async def boom(*a, **kw):
            raise ExtendError('Zeitraum nicht mehr verfügbar')

        monkeypatch.setattr(cli, 'record_from_past', boom)
        result = runner.invoke(cli.app, [*self.ARGS, '--no-export'])
        assert result.exit_code == 2
        assert 'nicht mehr verfügbar' in result.output

    def test_record_past_without_stream(self, cli_env):
        args = [a if a != 'zdf' else 'srf1' for a in self.ARGS]
        assert runner.invoke(cli.app, args).exit_code == 1

    def test_record_past_without_rendition(self, cli_env, monkeypatch):
        async def empty(client, monitor, url):
            return FakeMaster(with_video=False, with_audio=False)

        monkeypatch.setattr(cli, 'load_master', empty)
        assert runner.invoke(cli.app, self.ARGS).exit_code == 1


class TestProbeCommand:
    def make_template(self):
        return SegmentTemplate(
            template='https://c.test/seg_{0}.ts',
            fields=[UrlField(kind='affine', width=8, base=0)],
            seg_duration=4.0,
            ref_n=1000,
            ref_time=T0,
            media_playlist_url='m',
        )

    def test_probe_success(self, cli_env, monkeypatch, cdn):
        async def fake_load_media(client, monitor, url):
            from mediathek_capture.hls.playlist import MediaPlaylistInfo

            return MediaPlaylistInfo(
                url=url,
                target_duration=4.0,
                endlist=False,
                init_url=None,
                media_sequence=1000,
                segments=[],
            )

        template = self.make_template()
        monkeypatch.setattr(cli, 'load_media', fake_load_media)
        monkeypatch.setattr(cli, 'detect_template', lambda media: template)

        class FakeProber:
            def __init__(self, *a, on_progress=None, **kw):
                assert on_progress is not None
                on_progress('teste')

            async def find_oldest(self, n, lookback):
                return ProbeResult(
                    oldest_n=500,
                    oldest_time=T0,
                    newest_checked_n=n,
                    lookback_s=2000.0,
                    stats=ProbeStats(requests=42),
                )

        monkeypatch.setattr(cli, 'Prober', FakeProber)
        result = runner.invoke(cli.app, ['probe', 'zdf'])
        assert result.exit_code == 0, result.output
        assert 'n=500' in result.output
        assert '42 Probe-Requests' in result.output

    def test_probe_schema_not_recognized(self, cli_env, monkeypatch):
        async def fake_load_media(client, monitor, url):
            from mediathek_capture.hls.playlist import MediaPlaylistInfo

            return MediaPlaylistInfo(
                url=url,
                target_duration=4.0,
                endlist=False,
                init_url=None,
                media_sequence=0,
                segments=[],
            )

        def boom(media):
            raise SchemaNotRecognized('zufällig')

        monkeypatch.setattr(cli, 'load_media', fake_load_media)
        monkeypatch.setattr(cli, 'detect_template', boom)
        result = runner.invoke(cli.app, ['probe', 'zdf'])
        assert result.exit_code == 2
        assert 'zufällig' in result.output

    def test_timeshift_success(self, cli_env, monkeypatch, tmp_path):
        from types import SimpleNamespace

        source = SimpleNamespace(
            playlist_path=tmp_path / 'ts' / 'master.m3u8',
            start_time=T0,
            end_time=T0 + timedelta(hours=2),
            duration_s=7200.0,
        )

        async def fake_build(client, monitor, cfg, ch, out_dir, **kw):
            kw['on_progress']('probe läuft')
            return source

        monkeypatch.setattr(cli, 'build_timeshift', fake_build)
        result = runner.invoke(cli.app, ['timeshift', 'zdf'])
        assert result.exit_code == 0, result.output
        assert 'master.m3u8' in result.output
        assert 'protocol_whitelist' in result.output
        assert '2.00 h' in result.output

    def test_timeshift_unavailable(self, cli_env, monkeypatch):
        from mediathek_capture.preview.timeshift import TimeshiftUnavailable

        async def fake_build(*a, **kw):
            raise TimeshiftUnavailable('kein Zeitanker')

        monkeypatch.setattr(cli, 'build_timeshift', fake_build)
        result = runner.invoke(cli.app, ['timeshift', 'zdf'])
        assert result.exit_code == 2
        assert 'kein Zeitanker' in result.output

    def test_timeshift_without_stream(self, cli_env):
        assert runner.invoke(cli.app, ['timeshift', 'srf1']).exit_code == 1

    def test_probe_without_stream_or_rendition(self, cli_env, monkeypatch):
        assert runner.invoke(cli.app, ['probe', 'srf1']).exit_code == 1

        async def empty(client, monitor, url):
            return FakeMaster(with_video=False, with_audio=False)

        monkeypatch.setattr(cli, 'load_master', empty)
        assert runner.invoke(cli.app, ['probe', 'zdf']).exit_code == 1


@pytest.fixture
def session_in_store(cli_env):
    store = SessionStore(cli_env.recordings_path)
    from mediathek_capture.models import Channel

    channel = Channel(id='test', name='Test', master_url='m')
    video = Rendition(kind='muxed', playlist_url='v')
    session = store.create(channel, 'CliSession', 'm', video, None)
    segs = {1: SegmentRef(n=1, url='u', local_name='0000000001.ts', duration=4.0, state='done')}
    store.save_segments(session.id, 'video', segs)
    return session


class TestExtendExportCut:
    def test_extend_requires_direction(self, cli_env):
        assert runner.invoke(cli.app, ['extend', 'x']).exit_code != 0

    def test_extend_back_and_forward(self, cli_env, session_in_store, monkeypatch):
        async def fake_back(session, *a, **kw):
            return {'video': (10, 1)}

        async def fake_forward(session, *a, **kw):
            return {'video': (5, 0)}

        monkeypatch.setattr(cli, 'extend_back', fake_back)
        monkeypatch.setattr(cli, 'extend_forward', fake_forward)
        result = runner.invoke(cli.app, ['extend', 'CliSession', '--back', '2m', '--forward', '1m'])
        assert result.exit_code == 0, result.output
        assert '+10 Segmente vorne (1 fehlend)' in result.output
        assert '+5 Segmente hinten' in result.output

    def test_extend_to_time(self, cli_env, session_in_store, monkeypatch):
        captured = {}

        async def fake_back(session, *a, seconds=None, to_time=None, **kw):
            captured['to_time'] = to_time
            return {}

        monkeypatch.setattr(cli, 'extend_back', fake_back)
        result = runner.invoke(cli.app, ['extend', 'CliSession', '--to', '06:00'])
        assert result.exit_code == 0
        assert captured['to_time'] is not None

    def test_extend_forward_only(self, cli_env, session_in_store, monkeypatch):
        async def fake_forward(session, *a, **kw):
            return {'video': (1, 0)}

        monkeypatch.setattr(cli, 'extend_forward', fake_forward)
        result = runner.invoke(cli.app, ['extend', 'CliSession', '--forward', '1m'])
        assert result.exit_code == 0, result.output

    def test_export(self, cli_env, session_in_store, monkeypatch):
        async def fake_export(session, store, output=None, on_progress=None):
            assert on_progress is not None
            on_progress(0.5)
            return store.path(session.id) / 'export' / 'fertig.mkv'

        monkeypatch.setattr(cli, 'export_session', fake_export)
        result = runner.invoke(cli.app, ['export', 'CliSession'])
        assert result.exit_code == 0, result.output
        assert 'fertig.mkv' in result.output

    def test_cut_builds_preview_and_cuts(self, cli_env, session_in_store, monkeypatch):
        calls = {}

        async def fake_preview(session, _store):
            path = _store.path(session.id) / 'preview.mkv'
            path.write_bytes(b'X')
            return path

        async def fake_kf(src, dst, start, end, on_progress=None):
            calls['kf'] = (start, end)
            return dst

        async def fake_smart(src, dst, start, end, on_progress=None):
            calls['smart'] = (start, end)
            return dst

        monkeypatch.setattr(cli, 'build_preview', fake_preview)
        monkeypatch.setattr(cli, 'keyframe_cut', fake_kf)
        monkeypatch.setattr(cli, 'smart_cut', fake_smart)

        result = runner.invoke(cli.app, ['cut', 'CliSession', '--start', '10', '--end', '1:30'])
        assert result.exit_code == 0, result.output
        assert calls['kf'] == (10.0, 90.0)

        # zweiter Lauf: preview existiert schon, Smart-Cut mit H:MM:SS
        result = runner.invoke(
            cli.app,
            ['cut', 'CliSession', '--start', '0:00:05', '--end', '0:01:00', '--smart'],
        )
        assert result.exit_code == 0, result.output
        assert calls['smart'] == (5.0, 60.0)

    def test_sessions_listing(self, cli_env, session_in_store):
        result = runner.invoke(cli.app, ['sessions'])
        assert 'CliSession' in result.output
        assert 'video: 1/1' in result.output

    def test_sessions_empty(self, cli_env):
        result = runner.invoke(cli.app, ['sessions'])
        assert 'Keine Sessions' in result.output


class TestEpgAndSearch:
    @pytest.fixture(autouse=True)
    def fake_cache(self, cli_env, monkeypatch):
        FakeEpgCache.entries = [
            epg_entry('Tagesschau', 'ard'),
            epg_entry(
                'Läuft gerade',
                'ard',
                start=datetime.now().astimezone() - timedelta(minutes=5),
            ),
        ]
        monkeypatch.setattr(cli, 'EpgCache', FakeEpgCache)

    def test_epg_today(self):
        result = runner.invoke(cli.app, ['epg', 'ard'])
        assert result.exit_code == 0, result.output
        assert 'Tagesschau' in result.output
        assert '▶' in result.output  # Laufend-Markierung

    def test_epg_tomorrow_and_iso(self):
        assert runner.invoke(cli.app, ['epg', 'ard', '--day', 'morgen']).exit_code == 0
        assert runner.invoke(cli.app, ['epg', 'ard', '--day', '2026-07-05']).exit_code == 0

    def test_epg_without_provider(self):
        assert runner.invoke(cli.app, ['epg', 'dw']).exit_code == 1

    def test_epg_empty(self):
        FakeEpgCache.entries = []
        result = runner.invoke(cli.app, ['epg', 'ard'])
        assert 'Kein Programm' in result.output

    def test_search_epg(self):
        result = runner.invoke(cli.app, ['search', 'tagesschau'])
        assert result.exit_code == 0, result.output
        assert 'Tagesschau' in result.output

    def test_search_no_hits(self):
        result = runner.invoke(cli.app, ['search', 'xyzxyz'])
        assert 'Keine Treffer' in result.output

    def test_search_vod(self, monkeypatch):
        async def fake_vod(client, monitor, text, size=30):
            return [
                VodResult(
                    channel='WDR',
                    topic='Rock',
                    title='Konzert',
                    timestamp=T0,
                    duration_s=3600,
                    url_video='https://v/x.mp4',
                ),
                VodResult(
                    channel='ARD', topic='', title='Ohne Link', timestamp=None, duration_s=None
                ),
            ]

        monkeypatch.setattr(cli, 'search_vod', fake_vod)
        result = runner.invoke(cli.app, ['search', 'rock', '--vod'])
        assert 'Konzert' in result.output
        assert 'https://v/x.mp4' in result.output

    def test_search_vod_empty(self, monkeypatch):
        async def fake_vod(client, monitor, text, size=30):
            return []

        monkeypatch.setattr(cli, 'search_vod', fake_vod)
        result = runner.invoke(cli.app, ['search', 'nix', '--vod'])
        assert 'Keine Treffer' in result.output


class TestDownload:
    def test_download(self, cli_env, tmp_path, monkeypatch):
        captured = {}

        async def fake_ffmpeg(args, on_progress=None, duration_hint_s=None):
            captured['args'] = args
            assert on_progress is not None
            on_progress(1.0)

        monkeypatch.setattr(cli, 'run_ffmpeg', fake_ffmpeg)
        out = tmp_path / 'video.mkv'
        result = runner.invoke(cli.app, ['download', 'https://x/video.mp4', '-o', str(out)])
        assert result.exit_code == 0, result.output
        assert captured['args'][-1].endswith('video.mkv')

    def test_download_derives_name(self, cli_env, tmp_path, monkeypatch):
        async def fake_ffmpeg(args, on_progress=None, duration_hint_s=None):
            pass

        monkeypatch.setattr(cli, 'run_ffmpeg', fake_ffmpeg)
        import os

        os.chdir(tmp_path)
        result = runner.invoke(cli.app, ['download', 'https://x/clip.mp4?tok=1'])
        assert result.exit_code == 0, result.output
        assert 'clip.mp4' in result.output  # mp4 wird beibehalten
        result = runner.invoke(cli.app, ['download', 'https://x/stream'])
        assert 'stream.mkv' in result.output  # ohne Endung -> mkv


class TestTimerCommands:
    @pytest.fixture
    def fake_manager(self, cli_env, monkeypatch):
        class FakeManager:
            shared_jobs: ClassVar[dict] = {}

            def __init__(self, *a, **kw):
                self.jobs = FakeManager.shared_jobs

            def add(self, channel_id, title, start, end, **kw):
                from mediathek_capture.models import TimerJob

                job = TimerJob(
                    id='fx1',
                    channel_id=channel_id,
                    title=title,
                    start=start,
                    end=end,
                    pre_pad_s=kw.get('pre_pad_s') or 120,
                    post_pad_s=kw.get('post_pad_s') or 600,
                )
                self.jobs[job.id] = job
                return job

            def list_jobs(self):
                return list(self.jobs.values())

            def remove(self, job_id):
                if job_id not in self.jobs:
                    raise KeyError(job_id)
                del self.jobs[job_id]

            async def run(self, stop):
                pass

            async def on_system_resume(self):
                pass

        FakeManager.shared_jobs.clear()
        monkeypatch.setattr(cli, 'TimerManager', FakeManager)
        return FakeManager

    def test_timer_add(self, fake_manager):
        result = runner.invoke(
            cli.app,
            [
                'timer',
                'add',
                'zdf',
                '--start',
                '2026-07-05 20:15',
                '--end',
                '2026-07-05 21:45',
                '--pre',
                '1m',
                '--post',
                '5m',
            ],
        )
        assert result.exit_code == 0, result.output
        assert 'Timer fx1' in result.output

    def test_timer_add_epg(self, fake_manager, cli_env, monkeypatch):
        FakeEpgCache.entries = [epg_entry('Sportschau', 'ard')]
        monkeypatch.setattr(cli, 'EpgCache', FakeEpgCache)
        result = runner.invoke(cli.app, ['timer', 'add-epg', 'sportschau'])
        assert result.exit_code == 0, result.output
        assert 'Sportschau' in result.output

    def test_timer_add_epg_no_match(self, fake_manager, cli_env, monkeypatch):
        FakeEpgCache.entries = []
        monkeypatch.setattr(cli, 'EpgCache', FakeEpgCache)
        assert runner.invoke(cli.app, ['timer', 'add-epg', 'nix']).exit_code == 1

    def test_timer_list_and_rm(self, fake_manager):
        runner.invoke(
            cli.app,
            ['timer', 'add', 'zdf', '--start', '2026-07-05 20:15', '--end', '2026-07-05 21:45'],
        )
        result = runner.invoke(cli.app, ['timer', 'list'])
        assert 'fx1' in result.output
        result = runner.invoke(cli.app, ['timer', 'rm', 'fx1'])
        assert 'Gelöscht' in result.output
        result = runner.invoke(cli.app, ['timer', 'list'])
        assert 'Keine Timer' in result.output

    def test_daemon(self, fake_manager):
        result = runner.invoke(cli.app, ['daemon'])
        assert result.exit_code == 0, result.output
        assert 'Timer-Daemon' in result.output
        assert 'Energie: Suspend erlaubt' in result.output


class TestPowerCommands:
    @pytest.fixture
    def fake_probe(self, cli_env, monkeypatch):
        def install(ok: bool) -> None:
            async def probe(template):
                return ok

            monkeypatch.setattr(cli, 'probe_wake_command', probe)

        return install

    def test_power_status_wake_ok(self, fake_probe):
        fake_probe(True)
        result = runner.invoke(cli.app, ['power', 'status'])
        assert result.exit_code == 0, result.output
        assert 'Modus: inhibit' in result.output
        assert 'Aufwachen per RTC-Alarm möglich: ja' in result.output

    def test_power_status_wake_missing(self, fake_probe):
        fake_probe(False)
        result = runner.invoke(cli.app, ['power', 'status'])
        assert 'nein (siehe mcap power setup)' in result.output

    def test_power_setup_prints_sudoers_snippet(self, fake_probe):
        fake_probe(False)
        result = runner.invoke(cli.app, ['power', 'setup'])
        assert result.exit_code == 0, result.output
        assert 'NOPASSWD: /usr/sbin/rtcwake' in result.output
        assert '/etc/sudoers.d/mediathek-capture' in result.output
        assert 'Aufwachen möglich: nein' in result.output

    def test_record_holds_recording_reason(self, cli_env, monkeypatch):
        pms = []

        def capture_power(cfg):
            pm = make_fake_power(cfg)
            pms.append(pm)
            return pm

        monkeypatch.setattr(cli, 'create_power_manager', capture_power)
        held_during_run = []

        class FakeRecorder:
            def __init__(self, *a, **kw):
                pass

            def stop(self):
                pass

            async def run(self, duration_s=None):
                for task in list(pms[0]._tasks):
                    await task
                held_during_run.append(pms[0].status().reasons)

        monkeypatch.setattr(cli, 'LiveRecorder', FakeRecorder)
        result = runner.invoke(cli.app, ['record', 'zdf', '-d', '1s', '--no-export'])
        assert result.exit_code == 0, result.output
        assert held_during_run and held_during_run[0][0].startswith('recording:')
        assert pms[0].backend.released == ['sleep']  # nach der Aufnahme freigegeben


class TestNtpAndGui:
    def test_ntp_ok(self, cli_env, monkeypatch):
        class FakeChecker:
            def __init__(self, server):
                pass

            async def check(self):
                return NtpStatus(offset_s=0.5, checked_at=1.0)

        monkeypatch.setattr(cli, 'NtpChecker', FakeChecker)
        result = runner.invoke(cli.app, ['ntp'])
        assert result.exit_code == 0
        assert '+0.500 s' in result.output

    def test_ntp_warning(self, cli_env, monkeypatch):
        class FakeChecker:
            def __init__(self, server):
                pass

            async def check(self):
                return NtpStatus(offset_s=99.0, checked_at=1.0)

        monkeypatch.setattr(cli, 'NtpChecker', FakeChecker)
        result = runner.invoke(cli.app, ['ntp'])
        assert 'WARNUNG' in result.output

    def test_ntp_unreachable(self, cli_env, monkeypatch):
        class FakeChecker:
            def __init__(self, server):
                pass

            async def check(self):
                return NtpStatus(offset_s=None, checked_at=1.0, error='timeout')

        monkeypatch.setattr(cli, 'NtpChecker', FakeChecker)
        assert runner.invoke(cli.app, ['ntp']).exit_code == 1

    def test_gui_command(self, monkeypatch):
        import mediathek_capture.gui.app as gui_app

        monkeypatch.setattr(gui_app, 'run_gui', lambda: 0)
        result = runner.invoke(cli.app, ['gui'])
        assert result.exit_code == 0

    def test_main_entrypoint(self, monkeypatch):
        monkeypatch.setattr(cli, 'app', lambda: None)
        cli.main()
