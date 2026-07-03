"""Tests für HLS-Playlist-Parsing und Segment-Downloader."""

import httpx
import pytest

from mediathek_capture.hls.downloader import SegmentDownloader
from mediathek_capture.hls.playlist import load_master, load_media
from mediathek_capture.net import ConnectivityMonitor, fetch_text

from .conftest import make_client_for


class TestLoadMaster:
    async def test_separate_audio(self, cdn, client, monitor):
        master = await load_master(client, monitor, cdn.master_url)
        assert [v.kind for v in master.videos] == ['video', 'video']
        assert master.videos[0].resolution == '1920x1080'  # nach Bandbreite sortiert
        assert len(master.audios) == 1
        assert master.audios[0].language == 'de'

    async def test_muxed_without_audio_group(self, monitor):
        cdn2 = __import__('tests.conftest', fromlist=['FakeCdn']).FakeCdn(separate_audio=False)
        async with make_client_for(cdn2.handler) as c:
            master = await load_master(c, ConnectivityMonitor(c), cdn2.master_url)
        assert all(v.kind == 'muxed' for v in master.videos)
        assert master.audios == []

    async def test_media_playlist_directly(self, monitor):
        def handler(request):
            return httpx.Response(
                200,
                text='#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg_1.ts\n',
            )

        async with make_client_for(handler) as c:
            master = await load_master(c, ConnectivityMonitor(c), 'https://x.test/media.m3u8')
        assert len(master.videos) == 1
        assert master.videos[0].kind == 'muxed'

    async def test_duplicate_variants_deduped(self, monitor):
        text = (
            '#EXTM3U\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=640x360\nv1.m3u8\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=640x360\nv1b.m3u8\n'
        )

        async def handler(request):
            return httpx.Response(200, text=text)

        async with make_client_for(handler) as c:
            master = await load_master(c, ConnectivityMonitor(c), 'https://x.test/m.m3u8')
        assert len(master.videos) == 1


class TestSelectionHelpers:
    async def test_quality_selection(self, cdn, client, monitor):
        master = await load_master(client, monitor, cdn.master_url)

        def resolution(quality: str) -> str | None:
            rendition = master.video_by_quality(quality)
            assert rendition is not None
            return rendition.resolution

        assert resolution('best') == '1920x1080'
        assert resolution('540p') == '960x540'
        # unbekannte Qualität fällt auf beste zurück
        assert resolution('4321p') == '1920x1080'
        assert master.default_video is master.videos[0]

    async def test_quality_without_videos(self, cdn, client, monitor):
        master = await load_master(client, monitor, cdn.master_url)
        master.videos = []
        assert master.video_by_quality('best') is None
        assert master.default_video is None

    async def test_audio_selection(self, cdn, client, monitor):
        master = await load_master(client, monitor, cdn.master_url)
        de_audio = master.audio_by_language('de')
        assert de_audio is not None and de_audio.language == 'de'
        assert master.audio_by_language('fr') is master.audios[0]  # Fallback: erste
        assert master.audio_by_language(None) is master.audios[0]
        master.audios = []
        assert master.audio_by_language('de') is None


class TestLoadMedia:
    async def test_segments_with_pdt(self, cdn, client, monitor):
        media = await load_media(client, monitor, f'{cdn.BASE}/video-1080.m3u8')
        assert media.media_sequence == cdn.window_start
        assert len(media.segments) == cdn.window_size
        assert media.segments[0].program_date_time == cdn.seg_time(cdn.window_start)
        assert media.segments[0].duration == cdn.seg_duration
        assert not media.endlist
        assert media.init_url is None

    async def test_endlist_and_init_segment(self):
        text = (
            '#EXTM3U\n#EXT-X-TARGETDURATION:4\n'
            '#EXT-X-MAP:URI="init.mp4"\n'
            '#EXT-X-DISCONTINUITY\n'
            '#EXTINF:4,\nseg_1.m4s\n'
            '#EXT-X-ENDLIST\n'
        )

        def handler(request):
            return httpx.Response(200, text=text)

        async with make_client_for(handler) as c:
            media = await load_media(c, ConnectivityMonitor(c), 'https://x.test/m.m3u8')
        assert media.endlist
        assert media.init_url == 'https://x.test/init.mp4'
        assert media.segments[0].discontinuity

    async def test_http_error_raises(self):
        def handler(request):
            return httpx.Response(404)

        async with make_client_for(handler) as c:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_text(c, ConnectivityMonitor(c), 'https://x.test/m.m3u8')


class TestSegmentDownloader:
    async def test_download_success(self, cdn, client, monitor, tmp_path):
        dl = SegmentDownloader(client, monitor)
        dest = tmp_path / 'seg.ts'
        state, size = await dl.download(f'{cdn.BASE}/video-1080/seg_00001000.ts', dest)
        assert state == 'done' and size > 0
        assert dest.read_bytes().startswith(b'DATA')

    async def test_existing_file_is_kept(self, cdn, client, monitor, tmp_path):
        dest = tmp_path / 'seg.ts'
        dest.write_bytes(b'ALT')
        dl = SegmentDownloader(client, monitor)
        state, size = await dl.download(f'{cdn.BASE}/video-1080/seg_00001000.ts', dest)
        assert (state, size) == ('done', 3)
        assert dest.read_bytes() == b'ALT'

    async def test_missing_segment(self, cdn, client, monitor, tmp_path):
        cdn.gaps.add(1005)
        dl = SegmentDownloader(client, monitor)
        state, _ = await dl.download(f'{cdn.BASE}/video-1080/seg_00001005.ts', tmp_path / 's')
        assert state == 'missing'

    async def test_forbidden(self, monitor, tmp_path):
        def handler(request):
            return httpx.Response(403)

        async with make_client_for(handler) as c:
            dl = SegmentDownloader(c, ConnectivityMonitor(c))
            state, _ = await dl.download('https://x.test/seg_1.ts', tmp_path / 's')
        assert state == 'forbidden'

    async def test_server_errors_retry_then_error(self, tmp_path, monkeypatch):
        import mediathek_capture.hls.downloader as dlmod

        monkeypatch.setattr(dlmod, 'RETRY_DELAYS', (0.0, 0.0, 0.0))
        calls = 0

        def handler(request):
            nonlocal calls
            calls += 1
            return httpx.Response(500)

        async with make_client_for(handler) as c:
            dl = SegmentDownloader(c, ConnectivityMonitor(c))
            state, _ = await dl.download('https://x.test/seg_1.ts', tmp_path / 's')
        assert state == 'error'
        assert calls == 4  # 1 Versuch + 3 Retries
