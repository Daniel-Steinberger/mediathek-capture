"""Gemeinsame Fixtures: Fake-CDN (HLS über MockTransport), Stores, Config."""

import asyncio
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from mediathek_capture.config import AppConfig
from mediathek_capture.gui import services as services_mod
from mediathek_capture.gui.services import AppServices
from mediathek_capture.models import Channel
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.power.inhibit import SleepInhibitor
from mediathek_capture.power.manager import PowerManager
from mediathek_capture.recorder.live import LiveRecorder
from mediathek_capture.recorder.session import SessionStore
from mediathek_capture.scheduler import timers as timers_mod

T0 = datetime(2026, 7, 3, 12, 0, 0, tzinfo=timezone.utc)


class FakeCdn:
    """Simulierter HLS-Livesender für Offline-Tests.

    Liefert Master-Playlist, Media-Playlists (Video/Audio) mit
    PROGRAM-DATE-TIME und nummerierte Segmente. Konfigurierbar:
    Playlist-Fenster, ältestes noch abrufbares Segment (Probing),
    Lücken, Endlist, getrennte oder gemuxte Tonspur.
    """

    BASE = 'https://cdn.test/live'

    def __init__(
        self,
        window_start: int = 1000,
        window_size: int = 10,
        oldest_available: int = 0,
        separate_audio: bool = True,
        seg_duration: float = 4.0,
        endlist: bool = False,
        gaps: set[int] | None = None,
        query: str = '',
        with_pdt: bool = True,
        fmp4: bool = False,
    ):
        self.window_start = window_start
        self.window_size = window_size
        self.oldest_available = oldest_available
        self.separate_audio = separate_audio
        self.seg_duration = seg_duration
        self.endlist = endlist
        self.gaps = gaps or set()
        self.query = query
        self.with_pdt = with_pdt
        self.fmp4 = fmp4
        self.requests: list[str] = []
        self.head_status_override: int | None = None
        self.playlist_failures = 0  # nächste N Playlist-Abrufe scheitern (503)

    @property
    def master_url(self) -> str:
        return f'{self.BASE}/master.m3u8'

    def seg_time(self, n: int) -> datetime:
        return T0 + timedelta(seconds=n * self.seg_duration)

    def advance(self, count: int = 1) -> None:
        """Live-Fortschritt: Fenster rückt weiter."""
        self.window_start += count

    def rotate_token(self, new_query: str) -> None:
        """Token-Rotation: neue Playlist-Abrufe tragen die neue Query."""
        self.query = new_query

    def _master(self) -> str:
        lines = ['#EXTM3U', '#EXT-X-VERSION:4']
        if self.separate_audio:
            lines.append(
                '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="prog",NAME="Deutsch",'
                f'LANGUAGE="de",URI="{self.BASE}/audio.m3u8"'
            )
            audio_attr = ',AUDIO="prog"'
        else:
            audio_attr = ''
        for height, bw in ((1080, 5_000_000), (540, 1_600_000)):
            lines.append(
                f'#EXT-X-STREAM-INF:BANDWIDTH={bw},RESOLUTION={height * 16 // 9}x{height},'
                f'CODECS="avc1.64002a,mp4a.40.2"{audio_attr}'
            )
            lines.append(f'{self.BASE}/video-{height}.m3u8')
        return '\n'.join(lines) + '\n'

    def _media(self, kind: str) -> str:
        ext = 'ts' if kind.startswith('video') else 'aac'
        lines = [
            '#EXTM3U',
            '#EXT-X-VERSION:4',
            f'#EXT-X-TARGETDURATION:{int(self.seg_duration)}',
            f'#EXT-X-MEDIA-SEQUENCE:{self.window_start}',
        ]
        if self.fmp4:
            suffix = f'?{self.query}' if self.query else ''
            lines.append(f'#EXT-X-MAP:URI="{self.BASE}/{kind}/init.mp4{suffix}"')
        for n in range(self.window_start, self.window_start + self.window_size):
            if self.with_pdt:
                lines.append(
                    f'#EXT-X-PROGRAM-DATE-TIME:'
                    f'{self.seg_time(n).isoformat().replace("+00:00", "Z")}'
                )
            lines.append(f'#EXTINF:{self.seg_duration},')
            suffix = f'?{self.query}' if self.query else ''
            lines.append(f'{self.BASE}/{kind}/seg_{n:08d}.{ext}{suffix}')
        if self.endlist:
            lines.append('#EXT-X-ENDLIST')
        return '\n'.join(lines) + '\n'

    def _segment_status(self, n: int) -> int:
        if n in self.gaps:
            return 404
        if n < self.oldest_available or n >= self.window_start + self.window_size:
            return 404
        return 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(f'{request.method} {path}')
        if path.endswith('master.m3u8'):
            return httpx.Response(200, text=self._master())
        if path.endswith('.m3u8'):
            if self.playlist_failures > 0:
                self.playlist_failures -= 1
                return httpx.Response(503)
            kind = path.rsplit('/', 1)[-1].removesuffix('.m3u8')
            return httpx.Response(200, text=self._media(kind))
        # Segment-Anfragen: /live/<kind>/seg_<n>.<ext> bzw. init.mp4 (fMP4)
        name = path.rsplit('/', 1)[-1]
        if name.startswith('init.'):
            return httpx.Response(200, content=b'INIT')
        n = int(name.split('_')[1].split('.')[0])
        status = self._segment_status(n)
        if request.method == 'HEAD':
            if self.head_status_override is not None:
                return httpx.Response(self.head_status_override)
            return httpx.Response(status)
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, content=b'DATA' + str(n).encode())


@pytest.fixture
def cdn() -> FakeCdn:
    return FakeCdn()


@pytest.fixture
async def client(cdn):
    async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as c:
        yield c


@pytest.fixture
def monitor(client) -> ConnectivityMonitor:
    return ConnectivityMonitor(client)


@pytest.fixture
def cfg(tmp_path) -> AppConfig:
    return AppConfig(recordings_dir=str(tmp_path / 'recordings'), probe_concurrency=2)


@pytest.fixture
def store(cfg) -> SessionStore:
    return SessionStore(cfg.recordings_path)


@pytest.fixture
def channel(cdn) -> Channel:
    return Channel(id='test', name='Testsender', master_url=cdn.master_url)


def make_client_for(handler) -> httpx.AsyncClient:
    """Client mit beliebigem MockTransport-Handler (für Provider-Tests)."""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def url_path(url: str) -> str:
    return urlsplit(url).path


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, capture_output=True)


@pytest.fixture(scope='session')
def mini_video(tmp_path_factory) -> Path:
    """~6 s Testclip (h264+aac, Keyframe alle 0.5 s)."""
    out = tmp_path_factory.mktemp('media') / 'mini.mkv'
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
            'testsrc=duration=6:size=128x72:rate=10',
            '-f',
            'lavfi',
            '-i',
            'sine=frequency=440:duration=6',
            '-c:v',
            'libx264',
            '-preset',
            'ultrafast',
            '-g',
            '5',
            '-keyint_min',
            '5',
            '-pix_fmt',
            'yuv420p',
            '-c:a',
            'aac',
            '-shortest',
            str(out),
        ]
    )
    return out


@pytest.fixture(scope='session')
def mini_mpeg4(tmp_path_factory) -> Path:
    """Clip mit Nicht-h264-Codec (für den Smart-Cut-Fehlerpfad)."""
    out = tmp_path_factory.mktemp('media') / 'mini_mpeg4.mkv'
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
            'testsrc=duration=2:size=128x72:rate=10',
            '-c:v',
            'mpeg4',
            str(out),
        ]
    )
    return out


@pytest.fixture(scope='session')
def segment_files(tmp_path_factory) -> dict:
    """Echte TS-/AAC-Segmente à 1 s für den Session-Zusammenbau."""
    d = tmp_path_factory.mktemp('segments')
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
            'testsrc=duration=4:size=128x72:rate=10',
            '-c:v',
            'libx264',
            '-preset',
            'ultrafast',
            '-g',
            '10',
            '-f',
            'segment',
            '-segment_time',
            '1',
            str(d / 'video_%03d.ts'),
        ]
    )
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
            'sine=frequency=440:duration=4',
            '-c:a',
            'aac',
            '-f',
            'segment',
            '-segment_time',
            '1',
            str(d / 'audio_%03d.aac'),
        ]
    )
    return {
        'video': sorted(d.glob('video_*.ts')),
        'audio': sorted(d.glob('audio_*.aac')),
    }


class FakeInhibitLock:
    def __init__(self, backend, what):
        self.backend = backend
        self.what = what

    async def release(self):
        self.backend.released.append(self.what)


class FakeInhibitBackend:
    """Zeichnet take/release auf; optional dauerhaft fehlschlagend."""

    name = 'fake'

    def __init__(self, fail=False):
        self.fail = fail
        self.taken = []
        self.released = []

    async def take(self, what, why):
        if self.fail:
            raise RuntimeError('Backend gestört')
        self.taken.append(what)
        return FakeInhibitLock(self, what)


class PowerManagerUnderTest(PowerManager):
    """PowerManager mit deklariertem Zugriff auf das Fake-Backend."""

    backend: FakeInhibitBackend


def make_fake_power(cfg: AppConfig) -> PowerManagerUnderTest:
    """PowerManager ohne echten D-Bus/Subprozess (für CLI-/GUI-Tests)."""
    backend = FakeInhibitBackend()
    pm = PowerManagerUnderTest(cfg, SleepInhibitor([backend]))
    pm.backend = backend
    return pm


class AppServicesUnderTest(AppServices):
    """AppServices mit deklariertem Zugriff auf das Fake-CDN."""

    cdn: FakeCdn


def zdf_channel() -> Channel:
    """Realer Sender, dessen master-URL vom Fake-Handler bedient wird."""
    from mediathek_capture.channels import get_channel

    return get_channel('zdf')


@pytest.fixture
def gui_services(qapp, tmp_path, monkeypatch):
    """Echte AppServices, aber mit MockTransport, tmp-Verzeichnissen und
    schnellem Recorder-Polling."""
    cdn = FakeCdn(endlist=True)
    cfg = AppConfig(recordings_dir=str(tmp_path / 'rec'))
    monkeypatch.setattr(services_mod, 'load_config', lambda: cfg)
    monkeypatch.setattr(services_mod, 'cache_dir', lambda: tmp_path / 'cache')
    monkeypatch.setattr(timers_mod, 'timers_path', lambda: tmp_path / 'timers.json')
    monkeypatch.setattr(services_mod, 'create_power_manager', make_fake_power)
    monkeypatch.setattr(services_mod, 'save_config', lambda cfg: None)
    monkeypatch.setattr(
        services_mod,
        'make_client',
        lambda *a, **kw: httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)),
    )

    async def fast_sleep(self, seconds):
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=0.01)
        except TimeoutError:
            pass

    monkeypatch.setattr(LiveRecorder, '_sleep_or_stop', fast_sleep)

    services = AppServicesUnderTest()
    services.cdn = cdn
    yield services
    asyncio.run(services.shutdown())
