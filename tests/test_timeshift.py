"""Tests für die Timeshift-Vorschau (generierte VOD-Playlist, kein Download)."""

from datetime import timedelta

import httpx
import pytest

from mediathek_capture.models import Channel, EpgEntry
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.preview.timeshift import (
    TimeshiftUnavailable,
    build_timeshift,
    epg_blocks,
    refresh_timeshift,
    write_timeshift_window,
)

from .conftest import T0, FakeCdn, make_client_for


def make_channel(cdn: FakeCdn) -> Channel:
    return Channel(id='test', name='Testsender', master_url=cdn.master_url)


async def build(cdn: FakeCdn, cfg, tmp_path, **kw):
    async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
        monitor = ConnectivityMonitor(client)
        return await build_timeshift(client, monitor, cfg, make_channel(cdn), tmp_path / 'ts', **kw)


class TestBuild:
    async def test_writes_vod_playlists_with_separate_audio(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=900, query='tok=abc')
        source = await build(cdn, cfg, tmp_path)

        assert source.oldest_n == 900
        assert source.edge_n == 1006  # 1009 minus Hold-back 3
        assert source.start_time == T0 + timedelta(seconds=900 * 4)
        assert source.end_time == T0 + timedelta(seconds=1007 * 4)
        assert source.duration_s == (1007 - 900) * 4
        assert source.lookback_s == (1000 - 900) * 4

        video_text = (tmp_path / 'ts' / 'video.m3u8').read_text()
        assert '#EXT-X-PLAYLIST-TYPE:VOD' in video_text
        assert video_text.count('#EXTINF:') == 1006 - 900 + 1
        assert f'{cdn.BASE}/video-1080/seg_00000900.ts?tok=abc' in video_text
        assert f'{cdn.BASE}/video-1080/seg_00001006.ts?tok=abc' in video_text
        assert 'seg_00001007' not in video_text
        assert video_text.rstrip().endswith('#EXT-X-ENDLIST')

        audio_text = (tmp_path / 'ts' / 'audio.m3u8').read_text()
        assert f'{cdn.BASE}/audio/seg_00000900.aac?tok=abc' in audio_text
        assert f'{cdn.BASE}/audio/seg_00001006.aac?tok=abc' in audio_text

        master_text = (tmp_path / 'ts' / 'master.m3u8').read_text()
        assert 'URI="audio.m3u8"' in master_text
        assert 'LANGUAGE="de"' in master_text
        assert 'RESOLUTION=1920x1080' in master_text
        assert 'AUDIO="ts"' in master_text
        assert master_text.rstrip().endswith('video.m3u8')
        assert source.playlist_path == tmp_path / 'ts' / 'master.m3u8'

    async def test_muxed_channel_without_master_playlist(self, cfg, tmp_path):
        cdn = FakeCdn(separate_audio=False, oldest_available=995)
        source = await build(cdn, cfg, tmp_path)
        assert source.audio is None and source.audio_template is None
        assert source.playlist_path == tmp_path / 'ts' / 'video.m3u8'
        assert not (tmp_path / 'ts' / 'master.m3u8').exists()
        assert not (tmp_path / 'ts' / 'audio.m3u8').exists()

    async def test_endlist_without_holdback(self, cfg, tmp_path):
        cdn = FakeCdn(endlist=True, oldest_available=1000)
        source = await build(cdn, cfg, tmp_path)
        assert source.oldest_n == 1000
        assert source.edge_n == 1009  # kein Hold-back bei ENDLIST
        assert source.duration_s == 10 * 4

    async def test_tiny_window_clamps_edge(self, cfg, tmp_path):
        cdn = FakeCdn(window_size=3, oldest_available=1000)
        source = await build(cdn, cfg, tmp_path)
        assert source.edge_n == 1000  # Hold-back darf nicht vor das Fenster rutschen

    async def test_fmp4_init_map_with_token(self, cfg, tmp_path):
        cdn = FakeCdn(fmp4=True, query='tok=1', oldest_available=1000)
        await build(cdn, cfg, tmp_path)
        video_text = (tmp_path / 'ts' / 'video.m3u8').read_text()
        assert f'#EXT-X-MAP:URI="{cdn.BASE}/video-1080/init.mp4?tok=1"' in video_text

    async def test_without_pdt_unavailable(self, cfg, tmp_path):
        cdn = FakeCdn(with_pdt=False)
        with pytest.raises(TimeshiftUnavailable, match='Zeitanker'):
            await build(cdn, cfg, tmp_path)

    async def test_unrecognized_schema_unavailable(self, cfg, tmp_path):
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith('master.m3u8'):
                return httpx.Response(
                    200,
                    text='#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nhttps://x.test/v.m3u8\n',
                )
            segs = ''.join(
                f'#EXTINF:4,\nhttps://x.test/{name}.ts\n' for name in ('alpha', 'beta', 'gamma')
            )
            return httpx.Response(
                200, text=f'#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:1\n{segs}'
            )

        channel = Channel(id='x', name='X', master_url='https://x.test/master.m3u8')
        async with make_client_for(handler) as client:
            with pytest.raises(TimeshiftUnavailable, match='Schema'):
                await build_timeshift(
                    client, ConnectivityMonitor(client), cfg, channel, tmp_path / 'ts'
                )

    async def test_master_without_video_variant(self, cfg, tmp_path):
        def handler(request: httpx.Request) -> httpx.Response:
            # Variant-Playlist mit STREAM-INF ohne folgende URI-Zeile -> keine Videos
            return httpx.Response(200, text='#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n')

        channel = Channel(id='x', name='X', master_url='https://x.test/master.m3u8')
        async with make_client_for(handler) as client:
            with pytest.raises(TimeshiftUnavailable, match='Video-Variante'):
                await build_timeshift(
                    client, ConnectivityMonitor(client), cfg, channel, tmp_path / 'ts'
                )


class BareVariantCdn(FakeCdn):
    """Variante ohne RESOLUTION/CODECS-Attribute (Minimal-Master)."""

    def _master(self) -> str:
        return (
            '#EXTM3U\n'
            f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="prog",NAME="Deutsch",'
            f'LANGUAGE="de",URI="{self.BASE}/audio.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1000,AUDIO="prog"\n'
            f'{self.BASE}/video-1080.m3u8\n'
        )


class TestBareVariant:
    async def test_master_rendered_without_optional_attrs(self, cfg, tmp_path):
        cdn = BareVariantCdn(oldest_available=1000)
        source = await build(cdn, cfg, tmp_path)
        master_text = (tmp_path / 'ts' / 'master.m3u8').read_text()
        assert 'RESOLUTION' not in master_text
        assert 'CODECS' not in master_text
        assert 'BANDWIDTH=1000' in master_text
        assert source.audio is not None


class ExpiringCdn(FakeCdn):
    """Die ersten N HEAD-Anfragen liefern 403 (abgelaufenes Token)."""

    def __init__(self, head_403_budget: int, **kw):
        super().__init__(**kw)
        self.head_403_budget = head_403_budget

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == 'HEAD' and self.head_403_budget > 0:
            self.head_403_budget -= 1
            return httpx.Response(403)
        return super().handler(request)


class TestTokenRotation:
    async def test_token_expired_retry_succeeds(self, cfg, tmp_path):
        # genau 11 x 403 -> erster Prober wirft TokenExpired, Retry klappt
        cdn = ExpiringCdn(head_403_budget=11, oldest_available=998)
        source = await build(cdn, cfg, tmp_path)
        assert source.oldest_n == 998

    async def test_token_expired_twice_unavailable(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=900)
        cdn.head_status_override = 403  # bleibt dauerhaft 403
        with pytest.raises(TimeshiftUnavailable, match='Token'):
            await build(cdn, cfg, tmp_path)

    async def test_refresh_moves_edge_and_takes_new_token(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=995, query='tok=1')
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            source = await build_timeshift(client, monitor, cfg, make_channel(cdn), tmp_path / 'ts')
            assert source.edge_n == 1006

            cdn.advance(5)
            cdn.rotate_token('tok=2')
            fresh = await refresh_timeshift(client, monitor, cfg, source)

        assert fresh.edge_n == 1011
        assert fresh.oldest_n == source.oldest_n
        assert fresh.start_time == source.start_time
        assert fresh.end_time == T0 + timedelta(seconds=1012 * 4)
        assert fresh.playlist_path == source.playlist_path
        video_text = (tmp_path / 'ts' / 'video.m3u8').read_text()
        assert 'seg_00001011.ts?tok=2' in video_text
        assert 'seg_00000995.ts?tok=2' in video_text
        audio_text = (tmp_path / 'ts' / 'audio.m3u8').read_text()
        assert 'tok=2' in audio_text

    async def test_refresh_muxed_without_audio(self, cfg, tmp_path):
        cdn = FakeCdn(separate_audio=False, oldest_available=1000)
        async with httpx.AsyncClient(transport=httpx.MockTransport(cdn.handler)) as client:
            monitor = ConnectivityMonitor(client)
            source = await build_timeshift(client, monitor, cfg, make_channel(cdn), tmp_path / 'ts')
            cdn.advance(2)
            fresh = await refresh_timeshift(client, monitor, cfg, source)
        assert fresh.edge_n == source.edge_n + 2


class BrokenAudioCdn(FakeCdn):
    """Audio-Playlist ohne erkennbares Nummernschema."""

    def _media(self, kind: str) -> str:
        if kind == 'audio':
            segs = ''.join(
                f'#EXTINF:4,\n{self.BASE}/audio/{name}.aac\n' for name in ('alpha', 'beta', 'gamma')
            )
            return f'#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:1000\n{segs}'
        return super()._media(kind)


class BrokenAudioWithMuxedCdn(BrokenAudioCdn):
    """Zusätzlich eine gemuxte Variante als Ausweichweg."""

    def _master(self) -> str:
        extra = (
            f'#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n{self.BASE}/video-muxed.m3u8\n'
        )
        return super()._master() + extra


class TestAudioFallback:
    async def test_broken_audio_falls_back_to_muxed(self, cfg, tmp_path):
        cdn = BrokenAudioWithMuxedCdn(oldest_available=1000)
        source = await build(cdn, cfg, tmp_path)
        assert source.audio is None
        assert source.video.kind == 'muxed'
        assert source.video.resolution == '640x360'
        assert source.playlist_path == tmp_path / 'ts' / 'video.m3u8'

    async def test_broken_audio_without_muxed_unavailable(self, cfg, tmp_path):
        cdn = BrokenAudioCdn(oldest_available=1000)
        with pytest.raises(TimeshiftUnavailable):
            await build(cdn, cfg, tmp_path)


class TestWindowPlaylist:
    async def test_window_starts_near_target(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=900, query='tok=abc')
        source = await build(cdn, cfg, tmp_path)

        path, window_start = write_timeshift_window(source, 200.0)
        # Vorlauf 30 s, 4-s-Segmente: Fenster ab (200-30)//4*4 = 168 s
        assert window_start == 168.0
        assert path == source.playlist_path
        video_text = (tmp_path / 'ts' / 'video.m3u8').read_text()
        first = source.oldest_n + int(window_start / 4)
        assert f'seg_{first:08d}.ts' in video_text
        assert f'seg_{first - 1:08d}.ts' not in video_text  # nichts davor
        assert f'seg_{source.edge_n:08d}.ts' in video_text  # bis zur Live-Kante
        audio_text = (tmp_path / 'ts' / 'audio.m3u8').read_text()
        assert f'seg_{first:08d}.aac' in audio_text
        assert f'seg_{first - 1:08d}.aac' not in audio_text

    async def test_window_clamps_at_playlist_start(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=995)
        source = await build(cdn, cfg, tmp_path)
        _path, window_start = write_timeshift_window(source, 10.0)  # Ziel - Vorlauf < 0
        assert window_start == 0.0

    async def test_window_with_fmp4_keeps_init(self, cfg, tmp_path):
        cdn = FakeCdn(fmp4=True, query='tok=1', oldest_available=1000)
        source = await build(cdn, cfg, tmp_path)
        write_timeshift_window(source, 20.0)
        video_text = (tmp_path / 'ts' / 'video.m3u8').read_text()
        assert '#EXT-X-MAP:URI=' in video_text  # Init-URL bleibt im Fenster erhalten


class TestTimeMapping:
    async def test_time_at_and_pos_for_roundtrip(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=995)
        source = await build(cdn, cfg, tmp_path)
        assert source.time_at(0.0) == source.start_time
        assert source.pos_for(source.time_at(17.5)) == 17.5
        # Klemmen außerhalb des Fensters
        assert source.pos_for(source.start_time - timedelta(hours=1)) == 0.0
        assert source.pos_for(source.end_time + timedelta(hours=1)) == source.duration_s

    async def test_epg_blocks_clamped_and_filtered(self, cfg, tmp_path):
        cdn = FakeCdn(oldest_available=995)
        source = await build(cdn, cfg, tmp_path)

        def entry(start_s: float, end_s: float, title: str) -> EpgEntry:
            return EpgEntry(
                provider='ard',
                channel_id='test',
                start=source.start_time + timedelta(seconds=start_s),
                end=source.start_time + timedelta(seconds=end_s),
                title=title,
            )

        entries = [
            entry(10, 20, 'mittendrin'),
            entry(-30, 5, 'ragt vorne rein'),
            entry(-60, -10, 'komplett davor'),
            entry(source.duration_s + 10, source.duration_s + 20, 'komplett danach'),
        ]
        blocks = epg_blocks(entries, source)
        # ungeklemmt: der hereinragende Block behält seinen echten Anfang
        assert blocks == [
            (-30.0, 5.0, 'ragt vorne rein'),
            (10.0, 20.0, 'mittendrin'),
        ]
