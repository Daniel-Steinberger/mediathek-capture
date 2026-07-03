"""Tests für Session-Persistenz und lokale VOD-Playlists."""

from datetime import datetime, timezone

import pytest

from mediathek_capture.models import Rendition, SegmentRef
from mediathek_capture.recorder.session import (
    SessionStore,
    local_name_for,
    segment_ext,
)


def make_session(store: SessionStore, channel, title='Titel', audio=True):
    video = Rendition(kind='video', playlist_url='https://cdn.test/live/video-1080.m3u8')
    audio_r = Rendition(kind='audio', playlist_url='https://cdn.test/live/audio.m3u8')
    return store.create(channel, title, channel.master_url, video, audio_r if audio else None)


def seg(n: int, state='done', duration=4.0, disc=False) -> SegmentRef:
    return SegmentRef(
        n=n,
        url=f'https://cdn.test/live/video-1080/seg_{n:08d}.ts',
        local_name=f'{n:010d}.ts',
        duration=duration,
        wall_time=datetime(2026, 7, 3, tzinfo=timezone.utc),
        state=state,
        discontinuity=disc,
    )


class TestHelpers:
    def test_segment_ext(self):
        assert segment_ext('https://x/y/seg.aac?tok=1') == '.aac'
        assert segment_ext('https://x/y/ohne-endung') == '.ts'

    def test_local_name(self):
        assert local_name_for(42, 'https://x/a.m4s') == '0000000042.m4s'


class TestSessionLifecycle:
    def test_create_save_load(self, store, channel):
        session = make_session(store, channel)
        loaded = store.load(session.id)
        assert loaded.channel_id == 'test'
        assert loaded.video and loaded.audio
        assert store.segment_dir(session.id, 'video').is_dir()
        assert (store.path(session.id) / 'export').is_dir()

    def test_unique_ids_on_collision(self, store, channel, monkeypatch):
        s1 = make_session(store, channel, title='Gleich')
        s2 = make_session(store, channel, title='Gleich')
        # gleiche Sekunde -> Suffix -2 (oder verschiedene Timestamps)
        assert s1.id != s2.id

    def test_slug_empty_title(self, store, channel):
        session = make_session(store, channel, title='!!!')
        assert 'aufnahme' in session.id

    def test_resolve_exact_fragment_and_errors(self, store, channel):
        session = make_session(store, channel, title='Eindeutig')
        assert store.resolve(session.id).id == session.id
        assert store.resolve('Eindeutig').id == session.id
        with pytest.raises(KeyError, match='Keine Session'):
            store.resolve('nix')
        make_session(store, channel, title='Zwilling-A')
        make_session(store, channel, title='Zwilling-B')
        with pytest.raises(KeyError, match='Mehrdeutig'):
            store.resolve('Zwilling')

    def test_list_ids_empty_when_missing(self, store):
        assert store.list_ids() == []
        assert store.list_sessions() == []


class TestSegments:
    def test_save_load_roundtrip(self, store, channel):
        session = make_session(store, channel)
        segs = {n: seg(n) for n in (1, 2, 3)}
        store.save_segments(session.id, 'video', segs)
        loaded = store.load_segments(session.id, 'video')
        assert sorted(loaded) == [1, 2, 3]
        assert loaded[1].state == 'done'

    def test_load_missing_file(self, store, channel):
        session = make_session(store, channel)
        assert store.load_segments(session.id, 'video') == {}

    def test_coverage_counts(self, store, channel):
        session = make_session(store, channel)
        segs = {1: seg(1), 2: seg(2, state='missing'), 3: seg(3, state='pending')}
        store.save_segments(session.id, 'video', segs)
        assert store.coverage(session.id, 'video') == (1, 1, 3)


class TestLocalPlaylist:
    def test_playlist_content(self, store, channel):
        session = make_session(store, channel)
        segs = {
            1: seg(1),
            2: seg(2, state='missing'),  # wird übersprungen
            4: seg(4),  # Lücke zu 1 -> DISCONTINUITY
            5: seg(5, disc=True),
        }
        out = store.write_local_playlist(session, 'video', segs)
        text = out.read_text()
        assert text.startswith('#EXTM3U')
        assert text.count('#EXT-X-DISCONTINUITY') == 2
        assert 'segments/video/0000000001.ts' in text
        assert '0000000002.ts' not in text
        assert text.rstrip().endswith('#EXT-X-ENDLIST')

    def test_playlist_with_init_segment(self, store, channel):
        session = make_session(store, channel)
        session.video.init_local_name = 'init.mp4'
        out = store.write_local_playlist(session, 'video', {1: seg(1)})
        assert '#EXT-X-MAP:URI="segments/video/init.mp4"' in out.read_text()

    def test_playlist_audio_track(self, store, channel):
        session = make_session(store, channel)
        out = store.write_local_playlist(session, 'audio', {1: seg(1)})
        assert 'segments/audio/' in out.read_text()

    def test_playlist_empty(self, store, channel):
        session = make_session(store, channel)
        text = store.write_local_playlist(session, 'video', {}).read_text()
        assert '#EXT-X-ENDLIST' in text

    def test_playlist_without_durations(self, store, channel):
        session = make_session(store, channel)
        s = seg(1)
        s.duration = None
        text = store.write_local_playlist(session, 'video', {1: s}).read_text()
        assert '#EXTINF:6.00000,' in text
