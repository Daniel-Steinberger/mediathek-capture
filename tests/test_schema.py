"""Tests der Namensschema-Erkennung (probing/schema.py)."""

from datetime import datetime, timedelta, timezone

import pytest

from mediathek_capture.hls.playlist import MediaPlaylistInfo, SegmentInfo
from mediathek_capture.probing.schema import SchemaNotRecognized, detect_template


def make_media(urls: list[str], media_sequence: int, with_pdt: bool = True) -> MediaPlaylistInfo:
    t0 = datetime(2026, 7, 3, 12, 0, 0, tzinfo=timezone.utc)
    segments = [
        SegmentInfo(
            url=u,
            duration=4.0,
            program_date_time=(t0 + timedelta(seconds=4 * i)) if with_pdt else None,
            discontinuity=False,
        )
        for i, u in enumerate(urls)
    ]
    return MediaPlaylistInfo(
        url='https://example.org/master-1080p.m3u8',
        target_duration=4.0,
        endlist=False,
        init_url=None,
        media_sequence=media_sequence,
        segments=segments,
    )


def swr_url(seq: int) -> str:
    """SWR-Schema: Ringzähler 1..2000 im Dateinamen, Blockordner (seq-1)//2000."""
    ring = ((seq - 1) % 2000) + 1
    block = (seq - 1) // 2000
    return (
        'https://swr.example/hls/20260624T140946/master-1080p-5000/'
        f'{block:05d}/master-1080p-5000_{ring:05d}.ts'
    )


class TestSwrRingSchema:
    def test_detects_ring_and_block_across_wrap(self):
        seqs = range(201990, 202015)  # Umlauf bei 202000 -> 202001 enthalten
        media = make_media([swr_url(s) for s in seqs], media_sequence=201990)
        tpl = detect_template(media)
        # Reproduktion weit außerhalb des Fensters (rückwärts über den Umlauf)
        for seq in (195000, 199999, 202001, 210123):
            assert tpl.url_for(seq) == swr_url(seq)

    def test_time_mapping(self):
        seqs = range(201990, 202015)
        media = make_media([swr_url(s) for s in seqs], media_sequence=201990)
        tpl = detect_template(media)
        anchor = tpl.time_for(201990)
        assert anchor == datetime(2026, 7, 3, 12, 0, 0, tzinfo=timezone.utc)
        # 100 Segmente zurück = 400 s
        earlier = tpl.time_for(201890)
        assert anchor is not None and earlier is not None
        assert (anchor - earlier).total_seconds() == 400.0
        assert tpl.n_for(earlier) == 201890


class TestAffineSchema:
    def test_simple_counter(self):
        urls = [f'https://cdn.example/live/seg_{n}.ts' for n in range(5000, 5030)]
        media = make_media(urls, media_sequence=5000)
        tpl = detect_template(media)
        assert tpl.url_for(4711) == 'https://cdn.example/live/seg_4711.ts'

    def test_counter_with_offset_and_padding(self):
        urls = [f'https://cdn.example/live/chunk_{n + 77:08d}.aac' for n in range(900, 940)]
        media = make_media(urls, media_sequence=900)
        tpl = detect_template(media)
        assert tpl.url_for(100) == 'https://cdn.example/live/chunk_00000177.aac'

    def test_constant_timestamp_folder_stays_literal(self):
        urls = [f'https://cdn.example/20260703T090000/media_{n:06d}.ts' for n in range(100, 140)]
        media = make_media(urls, media_sequence=100)
        tpl = detect_template(media)
        assert '20260703T090000' in tpl.template
        assert tpl.url_for(99) == 'https://cdn.example/20260703T090000/media_000099.ts'


class TestQueryHandling:
    def test_stable_query_is_kept(self):
        urls = [f'https://cdn.example/seg_{n}.ts?hdnts=token123' for n in range(10, 40)]
        media = make_media(urls, media_sequence=10)
        tpl = detect_template(media)
        assert tpl.url_for(5) == 'https://cdn.example/seg_5.ts?hdnts=token123'


class TestRejection:
    def test_random_names_rejected(self):
        urls = [
            'https://cdn.example/a1b2c3.ts',
            'https://cdn.example/d4e5f6.ts',
            'https://cdn.example/07g8h9.ts',
        ]
        media = make_media(urls, media_sequence=0)
        with pytest.raises(SchemaNotRecognized):
            detect_template(media)

    def test_too_few_segments(self):
        media = make_media(['https://cdn.example/seg_1.ts'], media_sequence=1)
        with pytest.raises(SchemaNotRecognized):
            detect_template(media)

    def test_no_running_number(self):
        urls = ['https://cdn.example/static/segment.ts'] * 5
        media = make_media(urls, media_sequence=0)
        with pytest.raises(SchemaNotRecognized):
            detect_template(media)
