"""Tests der EPG-Provider (Fixtures in Form der echten API-Antworten),
des SQLite-Caches und der VOD-Suche."""

import json
from datetime import date, datetime, timezone

import httpx
import pytest

from mediathek_capture.epg import base as epg_base
from mediathek_capture.epg.ard import ArdEpgProvider
from mediathek_capture.epg.base import EpgError, provider_for
from mediathek_capture.epg.cache import EpgCache
from mediathek_capture.epg.orf import OrfEpgProvider
from mediathek_capture.epg.srf import SrfEpgProvider
from mediathek_capture.epg.zdf import ZdfEpgProvider
from mediathek_capture.models import Channel
from mediathek_capture.net import ConnectivityMonitor
from mediathek_capture.search.mediathekview import search_vod
from tests.conftest import make_client_for

DAY = date(2026, 7, 3)


def ard_channel() -> Channel:
    return Channel(
        id='ard', name='ARD', master_url='m', epg_provider='ard', epg_channel_id='daserste'
    )


ARD_FIXTURE = {
    'channels': [
        {
            'id': 'daserste',
            'timeSlots': [
                [
                    {
                        'title': 'Morgenmagazin',
                        'beginNet': '2026-07-03T05:30:00+02:00',
                        'broadcastEnd': '2026-07-03T09:00:00+02:00',
                        'subline': 'Livesendung',
                    },
                    {
                        'title': 'Ohne Ende',
                        'beginNet': '2026-07-03T09:00:00+02:00',
                        'duration': 1800,
                    },
                    {'title': 'Ohne Beginn'},  # wird übersprungen
                ],
                # auch ein direktes Dict (nicht Liste) muss verkraftet werden
                {
                    'title': 'Direkter Slot',
                    'beginNet': '2026-07-03T12:00:00+02:00',
                    'broadcastEnd': '2026-07-03T13:00:00+02:00',
                },
            ],
        }
    ]
}


class TestArdProvider:
    async def test_parses_timeslot_grid(self):
        async with make_client_for(lambda r: httpx.Response(200, json=ARD_FIXTURE)) as client:
            entries = await ArdEpgProvider().fetch_day(
                client, ConnectivityMonitor(client), ard_channel(), DAY
            )
        assert [e.title for e in entries] == ['Morgenmagazin', 'Ohne Ende', 'Direkter Slot']
        assert entries[0].subtitle == 'Livesendung'
        assert entries[1].duration_min == 30  # Ende aus duration berechnet


ZDF_FIXTURE = {
    'epgCluster': [
        {'channel': 'ZDFneo', 'teaser': [{'titel': 'Falsch', 'airtime': 'x', 'airtimeEnd': 'y'}]},
        {
            'channel': 'ZDF',
            'teaser': [
                {
                    'titel': 'heute journal',
                    'airtime': '03.07.2026 21:45',
                    'airtimeEnd': '03.07.2026 22:15',
                    'beschreibung': 'Nachrichten',
                },
                {
                    'headline': 'Nur Headline',
                    'airtime': '03.07.2026 22:15',
                    'airtimeEnd': '03.07.2026 23:00',
                },
                {'titel': 'Kaputte Zeit', 'airtime': 'gestern', 'airtimeEnd': 'heute'},
                {'titel': 'Ohne Zeiten'},
            ],
        },
    ]
}


class TestZdfProvider:
    async def test_parses_cluster(self):
        channel = Channel(
            id='zdf', name='ZDF', master_url='m', epg_provider='zdf', epg_channel_id='zdf'
        )
        async with make_client_for(lambda r: httpx.Response(200, json=ZDF_FIXTURE)) as client:
            entries = await ZdfEpgProvider().fetch_day(
                client, ConnectivityMonitor(client), channel, DAY
            )
        assert [e.title for e in entries] == ['heute journal', 'Nur Headline']
        assert entries[0].description == 'Nachrichten'
        assert entries[0].start.hour == 21
        offset = entries[0].start.utcoffset()
        assert offset is not None and offset.total_seconds() == 7200  # Europe/Berlin

    async def test_unknown_cluster_name_falls_back(self):
        channel = Channel(
            id='x', name='X', master_url='m', epg_provider='zdf', epg_channel_id='ZDF'
        )
        async with make_client_for(lambda r: httpx.Response(200, json=ZDF_FIXTURE)) as client:
            entries = await ZdfEpgProvider().fetch_day(
                client, ConnectivityMonitor(client), channel, DAY
            )
        assert entries  # 'ZDF' matcht direkt


ORF_LIVESTREAMS = {
    'orf1': {'id': 1180, 'items': []},
    'orf2': {
        'id': 1181,
        'items': [
            {
                'start': '2026-07-03T20:15:00+02:00',
                'end': '2026-07-03T21:00:00+02:00',
                'title': 'ZIB Spezial',
                'sub_headline': 'live',
            },
            {
                'start': '2026-07-04T09:00:00+02:00',
                'end': '2026-07-04T10:00:00+02:00',
                'title': 'Anderer Tag',  # falsches Datum -> gefiltert
            },
            {'start': '2026-07-03T22:00:00+02:00', 'title': 'Ohne Ende'},
        ],
    },
    'live_special': {'total': 0},  # kein dict mit id -> ignoriert
}

ORF_SCHEDULE = [
    {
        'main_channel_id': 1181,
        'date': '2026-07-03T19:30:00+02:00',
        'duration_seconds': 2700,
        'title': 'ZIB',
        'description': 'Nachrichten',
    },
    {
        'main_channel_id': 1180,
        'date': '2026-07-03T20:00:00+02:00',
        'duration_seconds': 600,
        'title': 'Anderer Kanal',
    },
    {'main_channel_id': 1181, 'title': 'Ohne Datum'},
    # Duplikat des Livestream-Eintrags -> Dedupe greift
    {
        'main_channel_id': 1181,
        'date': '2026-07-03T20:15:00+02:00',
        'duration_seconds': 2700,
        'title': 'ZIB Spezial',
    },
]


def orf_handler(request: httpx.Request) -> httpx.Response:
    assert request.headers.get('Authorization', '').startswith('Basic ')
    if request.url.path.endswith('/livestreams'):
        return httpx.Response(200, json=ORF_LIVESTREAMS)
    return httpx.Response(200, json=ORF_SCHEDULE)


class TestOrfProvider:
    def channel(self) -> Channel:
        return Channel(
            id='orf2', name='ORF 2', master_url='m', epg_provider='orf', epg_channel_id='orf2'
        )

    async def test_past_day_merges_schedule_and_livestreams(self, monkeypatch):
        async with make_client_for(orf_handler) as client:
            provider = OrfEpgProvider()
            entries = await provider.fetch_day(
                client, ConnectivityMonitor(client), self.channel(), DAY
            )
        titles = [e.title for e in entries]
        assert titles == ['ZIB', 'ZIB Spezial']  # dedupliziert, sortiert
        assert entries[0].description == 'Nachrichten'

    async def test_future_day_uses_only_livestreams(self, monkeypatch):
        import mediathek_capture.epg.orf as orf_mod

        class FakeDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)

        monkeypatch.setattr(orf_mod, 'datetime', FakeDateTime)
        requests = []

        def handler(request):
            requests.append(request.url.path)
            return orf_handler(request)

        async with make_client_for(handler) as client:
            entries = await OrfEpgProvider().fetch_day(
                client, ConnectivityMonitor(client), self.channel(), DAY
            )
        assert all('/schedule/' not in p for p in requests)
        assert [e.title for e in entries] == ['ZIB Spezial']

    async def test_channel_map_is_cached(self):
        calls = 0

        def handler(request):
            nonlocal calls
            if request.url.path.endswith('/livestreams'):
                calls += 1
            return orf_handler(request)

        async with make_client_for(handler) as client:
            provider = OrfEpgProvider()
            monitor = ConnectivityMonitor(client)
            await provider._channel_id_map(client, monitor)
            await provider._channel_id_map(client, monitor)
        assert calls == 1

    async def test_401_raises_epg_error(self):
        async with make_client_for(lambda r: httpx.Response(401)) as client:
            with pytest.raises(EpgError, match='App-Key'):
                await OrfEpgProvider().fetch_day(
                    client, ConnectivityMonitor(client), self.channel(), DAY
                )

    async def test_other_http_errors_pass_through(self):
        async with make_client_for(lambda r: httpx.Response(500)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await OrfEpgProvider().fetch_day(
                    client, ConnectivityMonitor(client), self.channel(), DAY
                )


SRF_FIXTURE = {
    'programGuide': [
        {'channel': {'title': 'SRF zwei'}, 'programList': [{'title': 'Falsch'}]},
        {
            'channel': {'title': 'SRF 1'},
            'programList': [
                {
                    'title': 'Tagesschau',
                    'startTime': '2026-07-03T19:30:00+02:00',
                    'endTime': '2026-07-03T20:00:00+02:00',
                    'subtitle': 'Hauptausgabe',
                    'lead': 'Nachrichten aus der Schweiz',
                },
                {'title': 'Ohne Zeiten'},
            ],
        },
        {'programList': [{'title': 'Ohne Kanal'}]},
    ]
}


class TestSrfProvider:
    async def test_parses_matching_channel(self):
        channel = Channel(
            id='srf1', name='SRF 1', master_url='', epg_provider='srf', epg_channel_id='SRF 1'
        )
        async with make_client_for(lambda r: httpx.Response(200, json=SRF_FIXTURE)) as client:
            entries = await SrfEpgProvider().fetch_day(
                client, ConnectivityMonitor(client), channel, DAY
            )
        assert [e.title for e in entries] == ['Tagesschau']
        assert entries[0].description == 'Nachrichten aus der Schweiz'


class TestRegistry:
    def test_provider_for_known_channels(self):
        assert isinstance(provider_for(ard_channel()), ArdEpgProvider)
        assert provider_for(Channel(id='x', name='X', master_url='m')) is None
        unknown = Channel(id='x', name='X', master_url='m', epg_provider='gibtsnicht')
        assert provider_for(unknown) is None

    def test_ensure_loaded_idempotent(self):
        epg_base._ensure_loaded()
        count = len(epg_base._registry)
        epg_base._ensure_loaded()
        assert len(epg_base._registry) == count


class TestEpgCache:
    def make_cache(self, tmp_path) -> EpgCache:
        return EpgCache(tmp_path / 'epg.sqlite', ttl_s=3600)

    async def test_fetch_store_and_cache_hit(self, tmp_path):
        cache = self.make_cache(tmp_path)
        calls = 0

        def handler(request):
            nonlocal calls
            calls += 1
            return httpx.Response(200, json=ARD_FIXTURE)

        async with make_client_for(handler) as client:
            monitor = ConnectivityMonitor(client)
            first = await cache.get_day(client, monitor, ard_channel(), DAY)
            second = await cache.get_day(client, monitor, ard_channel(), DAY)
        assert calls == 1  # zweiter Abruf aus dem Cache
        assert [e.title for e in second] == [e.title for e in first]
        assert second[0].subtitle == 'Livesendung'
        cache.close()

    async def test_force_bypasses_cache(self, tmp_path):
        cache = self.make_cache(tmp_path)
        calls = 0

        def handler(request):
            nonlocal calls
            calls += 1
            return httpx.Response(200, json=ARD_FIXTURE)

        async with make_client_for(handler) as client:
            monitor = ConnectivityMonitor(client)
            await cache.get_day(client, monitor, ard_channel(), DAY)
            await cache.get_day(client, monitor, ard_channel(), DAY, force=True)
        assert calls == 2
        cache.close()

    async def test_provider_error_returns_stale_data(self, tmp_path):
        cache = self.make_cache(tmp_path)
        fail = False

        def handler(request):
            if fail:
                return httpx.Response(500)
            return httpx.Response(200, json=ARD_FIXTURE)

        async with make_client_for(handler) as client:
            monitor = ConnectivityMonitor(client)
            await cache.get_day(client, monitor, ard_channel(), DAY)
            fail = True
            stale = await cache.get_day(client, monitor, ard_channel(), DAY, force=True)
        assert stale and stale[0].title == 'Morgenmagazin'
        cache.close()

    async def test_channel_without_provider_yields_empty(self, tmp_path):
        cache = self.make_cache(tmp_path)
        channel = Channel(id='dw', name='DW', master_url='m')
        async with make_client_for(lambda r: httpx.Response(500)) as client:
            entries = await cache.get_day(client, ConnectivityMonitor(client), channel, DAY)
        assert entries == []
        cache.close()

    async def test_get_days_fans_out_and_skips_non_epg(self, tmp_path):
        cache = self.make_cache(tmp_path)
        channels = [ard_channel(), Channel(id='dw', name='DW', master_url='m')]
        async with make_client_for(lambda r: httpx.Response(200, json=ARD_FIXTURE)) as client:
            entries = await cache.get_days(
                client, ConnectivityMonitor(client), channels, [DAY, date(2026, 7, 4)]
            )
        # 2 Tage x 1 EPG-Sender x 3 Einträge
        assert len(entries) == 6
        cache.close()


VOD_RESPONSE = {
    'result': {
        'results': [
            {
                'channel': 'WDR',
                'topic': 'Rockpalast',
                'title': 'Konzert',
                'timestamp': 1780500000,
                'duration': 3600,
                'url_video': 'https://v.test/mid.mp4',
                'url_video_hd': 'https://v.test/hd.mp4',
                'url_video_low': 'https://v.test/low.mp4',
            },
            {'channel': 'ARD', 'topic': '', 'title': 'Ohne URLs', 'timestamp': None},
        ]
    }
}


class TestMediathekView:
    async def test_search_parses_results(self):
        captured = {}

        def handler(request):
            captured['content_type'] = request.headers['Content-Type']
            captured['body'] = json.loads(request.content)
            return httpx.Response(200, json=VOD_RESPONSE)

        async with make_client_for(handler) as client:
            results = await search_vod(client, ConnectivityMonitor(client), 'rockpalast', size=5)
        assert captured['content_type'] == 'text/plain'
        assert captured['body']['queries'][0]['query'] == 'rockpalast'
        assert results[0].best_url == 'https://v.test/hd.mp4'
        assert results[0].timestamp is not None
        assert results[1].best_url is None
        assert results[1].timestamp is None

    async def test_api_error_raises(self):
        async with make_client_for(
            lambda r: httpx.Response(200, json={'err': ['kaputt']})
        ) as client:
            with pytest.raises(RuntimeError, match='kaputt'):
                await search_vod(client, ConnectivityMonitor(client), 'x')


class TestEnsureLoadedImports:
    def test_registry_reimports_providers(self, monkeypatch):
        import sys

        package = sys.modules['mediathek_capture.epg']
        for name in ('ard', 'orf', 'srf', 'zdf'):
            monkeypatch.delitem(sys.modules, f'mediathek_capture.epg.{name}')
            monkeypatch.delattr(package, name)
        monkeypatch.setattr(epg_base, '_registry', {})
        assert provider_for(ard_channel()) is not None  # Import registriert neu
