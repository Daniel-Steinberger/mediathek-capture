"""Tests für Datenmodelle, Konfiguration, Pfade und Senderliste."""

from datetime import datetime, timezone

import pytest

from mediathek_capture import channels as channels_mod
from mediathek_capture.channels import all_channels, get_channel
from mediathek_capture.config import AppConfig, config_path, load_config, save_config
from mediathek_capture.models import (
    Channel,
    EpgEntry,
    RecordingSession,
    Rendition,
    SegmentTemplate,
    TrackState,
    UrlField,
)
from mediathek_capture.storage import paths as paths_mod
from mediathek_capture.storage.paths import (
    atomic_write_text,
    cache_dir,
    config_dir,
    data_dir,
    default_recordings_dir,
    free_space_bytes,
)

T0 = datetime(2026, 7, 3, 12, 0, 0, tzinfo=timezone.utc)


class TestRendition:
    def test_video_label(self):
        r = Rendition(kind='video', resolution='1920x1080', bandwidth=5_000_000, playlist_url='u')
        assert r.label == '1920x1080 (5.0 Mbit/s)'

    def test_video_label_unknown(self):
        r = Rendition(kind='muxed', playlist_url='u')
        assert r.label == '? (?)'

    def test_audio_label_language(self):
        r = Rendition(kind='audio', language='de', playlist_url='u')
        assert r.label == 'Audio de'

    def test_audio_label_fallbacks(self):
        assert Rendition(kind='audio', name='Klar', playlist_url='u').label == 'Audio Klar'
        assert Rendition(kind='audio', group_id='g1', playlist_url='u').label == 'Audio g1'
        assert Rendition(kind='audio', playlist_url='u').label == 'Audio ?'


class TestUrlField:
    def test_affine(self):
        assert UrlField(kind='affine', width=1, base=7).value_for(10) == 17

    def test_ring(self):
        f = UrlField(kind='ring', width=5, offset=1999, modulus=2000, base=1)
        assert f.value_for(202_000) == 2000
        assert f.value_for(202_001) == 1

    def test_div(self):
        f = UrlField(kind='div', width=5, offset=1999, modulus=2000, base=-1)
        assert f.value_for(202_000) == 100
        assert f.value_for(202_001) == 101


class TestSegmentTemplate:
    def make(self, ref_time=T0) -> SegmentTemplate:
        return SegmentTemplate(
            template='https://c.test/{0}/x_{1}.ts',
            fields=[
                UrlField(kind='div', width=5, offset=0, modulus=100, base=0),
                UrlField(kind='affine', width=8, base=0),
            ],
            query='tok=1',
            seg_duration=4.0,
            ref_n=1000,
            ref_time=ref_time,
            media_playlist_url='https://c.test/m.m3u8',
        )

    def test_url_for_with_query(self):
        assert self.make().url_for(1234) == 'https://c.test/00012/x_00001234.ts?tok=1'

    def test_time_mapping_roundtrip(self):
        tpl = self.make()
        t = tpl.time_for(1100)
        assert t is not None and (t - T0).total_seconds() == 400.0
        assert tpl.n_for(t) == 1100

    def test_time_mapping_without_anchor(self):
        tpl = self.make(ref_time=None)
        assert tpl.time_for(1) is None
        assert tpl.n_for(T0) is None


class TestSessionAndEpg:
    def test_tracks_property(self):
        video = TrackState(rendition=Rendition(kind='video', playlist_url='v'))
        audio = TrackState(rendition=Rendition(kind='audio', playlist_url='a'))
        s = RecordingSession(
            id='s1',
            channel_id='c',
            channel_name='C',
            title='t',
            created_at=T0,
            master_url='m',
            video=video,
            audio=audio,
        )
        assert [k for k, _ in s.tracks] == ['video', 'audio']
        s2 = s.model_copy(update={'video': None, 'audio': None})
        assert s2.tracks == []

    def test_epg_duration(self):
        e = EpgEntry(
            provider='p',
            channel_id='c',
            start=T0,
            end=T0.replace(hour=13, minute=30),
            title='T',
        )
        assert e.duration_min == 90


class TestConfig:
    def test_roundtrip(self, tmp_path, monkeypatch):
        monkeypatch.setattr(paths_mod.platformdirs, 'user_config_dir', lambda app: str(tmp_path))
        cfg = AppConfig(recordings_dir='/tmp/rec', pre_pad_s=42)
        save_config(cfg)
        assert config_path().exists()
        loaded = load_config()
        assert loaded.pre_pad_s == 42
        assert loaded.recordings_path.name == 'rec'

    def test_load_defaults_without_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(paths_mod.platformdirs, 'user_config_dir', lambda app: str(tmp_path))
        cfg = load_config()
        assert cfg.post_pad_s == 600

    def test_save_escapes_and_bool(self, tmp_path, monkeypatch):
        monkeypatch.setattr(paths_mod.platformdirs, 'user_config_dir', lambda app: str(tmp_path))

        class Extended(AppConfig):
            flag: bool = True

        save_config(Extended(recordings_dir='/a"b\\c'))
        text = config_path().read_text()
        assert 'flag = true' in text
        assert '\\"' in text
        assert '\\\\' in text


class TestPaths:
    def test_dirs_are_paths(self):
        for fn in (config_dir, cache_dir, data_dir, default_recordings_dir):
            assert fn().is_absolute()

    def test_default_recordings_respects_env(self, monkeypatch, tmp_path):
        monkeypatch.setenv('XDG_VIDEOS_DIR', str(tmp_path))
        assert default_recordings_dir() == tmp_path / 'mediathek-capture'

    def test_free_space_walks_up_to_existing(self, tmp_path):
        assert free_space_bytes(tmp_path / 'gibt' / 'es' / 'nicht') > 0

    def test_atomic_write(self, tmp_path):
        target = tmp_path / 'sub' / 'file.json'
        atomic_write_text(target, 'inhalt')
        assert target.read_text() == 'inhalt'
        assert not target.with_suffix('.json.tmp').exists()


class TestChannels:
    def test_all_channels_loaded(self):
        chs = all_channels()
        assert len(chs) > 40
        assert all(isinstance(c, Channel) for c in chs)

    def test_get_by_id_and_name(self):
        assert get_channel('zdf').name == 'ZDF'
        assert get_channel('SWR RP').id == 'swr-rp'

    def test_get_by_unique_substring(self):
        assert get_channel('tagesschau').id == 'tagesschau24'

    def test_unknown_raises(self):
        with pytest.raises(KeyError, match='Unbekannter'):
            get_channel('gibtesnicht')

    def test_ambiguous_raises(self):
        with pytest.raises(KeyError, match='Mehrdeutig'):
            get_channel('wdr-lz')

    def test_cache_is_reused(self):
        channels_mod.all_channels.cache_clear()
        assert all_channels() is all_channels()
