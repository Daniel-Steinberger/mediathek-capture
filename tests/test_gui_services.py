"""Tests für AppServices (GUI-Dienste) mit Fake-CDN statt echtem Netz."""

import asyncio
from typing import cast

import pytest

from mediathek_capture.gui import services as services_mod
from mediathek_capture.gui.services import run_bg
from tests.conftest import PowerManagerUnderTest, zdf_channel


class TestRecordingFlow:
    def test_start_and_finish_recording(self, gui_services):
        services = gui_services
        services.cdn.window_start = 1000
        progress, finished = [], []
        services.recording_progress.connect(lambda *a: progress.append(a))
        services.recording_finished.connect(finished.append)

        async def scenario():
            session = await services.start_recording(
                zdf_channel(), quality='best', title='GUI-Test'
            )
            session.target_start = services.cdn.seg_time(1008)
            assert services.is_recording(session.id)
            await asyncio.gather(*services._recorder_tasks)
            return session

        session = asyncio.run(scenario())
        assert not services.is_recording(session.id)
        assert finished == [session.id]
        assert progress and progress[0][0] == session.id
        segs = services.store.load_segments(session.id, 'video')
        assert segs  # es wurde tatsächlich aufgezeichnet

    def test_start_recording_without_rendition(self, gui_services, monkeypatch):
        class EmptyMaster:
            def video_by_quality(self, q):
                return None

        async def empty(*a, **kw):
            return EmptyMaster()

        monkeypatch.setattr(services_mod, 'load_master', empty)
        with pytest.raises(RuntimeError, match='Keine Video-Rendition'):
            asyncio.run(gui_services.start_recording(zdf_channel()))

    def test_start_past_recording_historic(self, gui_services):
        """Ende in der Vergangenheit: rein historischer Download (Fall B)."""
        services = gui_services
        cdn = services.cdn
        finished = []
        services.recording_finished.connect(finished.append)

        async def scenario():
            session = await services.start_past_recording(
                zdf_channel(), start=cdn.seg_time(1002), end=cdn.seg_time(1006)
            )
            await asyncio.gather(*services._recorder_tasks)
            return session

        session = asyncio.run(scenario())
        assert finished == [session.id]
        assert services.store.load(session.id).status == 'complete'
        segs = services.store.load_segments(session.id, 'video')
        assert sorted(segs) == [1002, 1003, 1004, 1005]
        power = cast(PowerManagerUnderTest, services.power)
        assert power.backend.released  # Suspend-Inhibit wieder freigegeben

    def test_start_past_recording_live_with_backfill(self, gui_services):
        """Ende offen: LiveRecorder (endlist beendet ihn) plus Backfill (Fall A)."""
        services = gui_services

        async def scenario():
            session = await services.start_past_recording(
                zdf_channel(), start=services.cdn.seg_time(995)
            )
            await asyncio.gather(*services._recorder_tasks)
            return session

        session = asyncio.run(scenario())
        assert not services.is_recording(session.id)
        segs = services.store.load_segments(session.id, 'video')
        assert min(segs) == 995  # Anfang rückwirkend ergänzt

    def test_past_recording_seeds_from_cache(self, gui_services, tmp_path):
        """Cache-Modus: bereits gecachte Segmente werden nicht erneut geladen."""
        import asyncio

        from mediathek_capture.preview.timeshift import build_timeshift

        services = gui_services
        cdn = services.cdn
        services.cfg.timeshift_cache = True

        async def scenario():
            source = await build_timeshift(
                services.client,
                services.monitor,
                services.cfg,
                zdf_channel(),
                tmp_path / 'ts',
            )
            await services.timeshift_cache.prefetch(
                source,
                services.client,
                services.monitor,
                services.cfg,
                source.pos_for(cdn.seg_time(1004)),
            )
            cdn.requests.clear()
            session = await services.start_past_recording(
                zdf_channel(), start=cdn.seg_time(1002), end=cdn.seg_time(1006)
            )
            await asyncio.gather(*services._recorder_tasks)
            return session

        session = asyncio.run(scenario())
        assert services.store.load(session.id).status == 'complete'
        fetched = [r for r in cdn.requests if 'GET' in r and '/video-1080/seg_' in r]
        for n in range(1002, 1006):  # geseedete Segmente nicht erneut geholt
            assert not any(f'seg_{n:08d}' in r for r in fetched)

    def test_stop_recording(self, gui_services):
        services = gui_services
        services.cdn.endlist = False

        async def scenario():
            session = await services.start_recording(zdf_channel())
            await asyncio.sleep(0.05)
            services.stop_recording(session.id)
            await asyncio.gather(*services._recorder_tasks)
            services.stop_recording('unbekannt')  # no-op

        asyncio.run(scenario())

    def test_connectivity_signal_wired(self, gui_services):
        states = []
        gui_services.connectivity_changed.connect(states.append)
        gui_services.monitor._set_state(False)
        gui_services.monitor._set_state(True)
        assert states == [False, True]

    def test_timer_event_signal_wired(self, gui_services):
        events = []
        gui_services.timer_event.connect(lambda jid, ev: events.append(ev))
        job = gui_services.timer_manager.add(
            'zdf',
            'X',
            __import__('datetime').datetime.now().astimezone(),
            __import__('datetime').datetime.now().astimezone(),
        )
        gui_services.timer_manager._on_event(job, 'started')
        assert events == ['started']

    def test_background_start_and_shutdown(self, gui_services, monkeypatch):
        from mediathek_capture.scheduler.ntp import NtpChecker, NtpStatus

        async def fake_check(self):
            self.status = NtpStatus(offset_s=0.0, checked_at=1.0)
            return self.status

        monkeypatch.setattr(NtpChecker, 'check', fake_check)

        async def scenario():
            gui_services.start_background()
            await asyncio.sleep(0.05)
            await gui_services.shutdown()

        asyncio.run(scenario())
        assert gui_services._timer_task.cancelled() or gui_services._timer_task.done()


class TestPowerWiring:
    def test_status_signal_carries_summary(self, gui_services):
        texts = []
        gui_services.power_status_changed.connect(texts.append)
        gui_services.power._notify_status()
        assert texts == ['Suspend erlaubt']

    def test_recording_holds_and_releases_power_reason(self, gui_services):
        services = gui_services
        power = cast(PowerManagerUnderTest, services.power)

        async def scenario():
            session = await services.start_recording(zdf_channel())
            for task in list(power._tasks):
                await task
            assert power.status().reasons == [f'recording:{session.id}']
            await asyncio.gather(*services._recorder_tasks)
            for task in list(power._tasks):
                await task

        asyncio.run(scenario())
        assert power.backend.released == ['sleep']

    def test_timer_manager_reports_to_power(self, gui_services):
        from datetime import datetime, timedelta

        power = cast(PowerManagerUnderTest, gui_services.power)
        start = datetime.now().astimezone() + timedelta(hours=1)

        async def scenario():
            job = gui_services.timer_manager.add('zdf', 'X', start, start + timedelta(hours=1))
            for task in list(power._tasks):
                await task
            assert power.status().reasons == ['timer-pending']
            gui_services.timer_manager.remove(job.id)
            for task in list(power._tasks):
                await task

        asyncio.run(scenario())
        assert not power.status().active


class TestRunBg:
    def test_success(self):
        async def ok():
            return 42

        async def scenario():
            task = run_bg(ok())
            return await task

        assert asyncio.run(scenario()) == 42

    def test_error_reports_callback(self):
        errors = []

        async def boom():
            raise ValueError('kaputt')

        async def scenario():
            await run_bg(boom(), errors.append)

        asyncio.run(scenario())
        assert errors == ['kaputt']

    def test_error_without_callback_is_logged(self, caplog):
        async def boom():
            raise ValueError('leise')

        async def scenario():
            await run_bg(boom())

        with caplog.at_level('ERROR'):
            asyncio.run(scenario())
        assert any('Hintergrund-Task' in r.message for r in caplog.records)


class TestShutdownStopsRecorders:
    def test_active_recorder_is_stopped_on_shutdown(self, gui_services):
        services = gui_services
        services.cdn.endlist = False  # Aufnahme läuft weiter

        async def scenario():
            await services.start_recording(zdf_channel())
            await asyncio.sleep(0.03)
            await services.shutdown()  # stoppt laufende Recorder
            await asyncio.gather(*services._recorder_tasks, return_exceptions=True)

        asyncio.run(scenario())
        assert not services._recorders
