"""Tests für NTP-Prüfung und Timer-Manager."""

import asyncio
from datetime import datetime, timedelta

import pytest

from mediathek_capture.scheduler import ntp as ntp_mod
from mediathek_capture.scheduler import timers as timers_mod
from mediathek_capture.scheduler.ntp import NtpChecker, NtpStatus
from mediathek_capture.scheduler.timers import TimerManager


class TrackedTimerManager(TimerManager):
    """TimerManager mit deklariertem Event-Log für Tests."""

    events: list[tuple[str, str]]


class FakeNtpResponse:
    offset = 1.25


class FakeNtpClient:
    def request(self, server, version, timeout):
        return FakeNtpResponse()


class FailingNtpClient:
    def request(self, server, version, timeout):
        raise OSError('UDP gefiltert')


class TestNtpChecker:
    async def test_successful_check(self, monkeypatch):
        monkeypatch.setattr(ntp_mod.ntplib, 'NTPClient', FakeNtpClient)
        checker = NtpChecker('pool.test')
        status = await checker.check()
        assert status.offset_s == 1.25
        assert checker.offset_s == 1.25
        assert not status.is_warning(2.0)
        assert status.is_warning(1.0)

    async def test_failed_check_keeps_running(self, monkeypatch):
        monkeypatch.setattr(ntp_mod.ntplib, 'NTPClient', FailingNtpClient)
        checker = NtpChecker('pool.test')
        status = await checker.check()
        assert status.offset_s is None
        assert status.error is not None and 'UDP' in status.error
        assert checker.offset_s == 0.0  # Fallback: Systemzeit
        assert not status.is_warning(2.0)

    async def test_ensure_fresh_caches(self, monkeypatch):
        calls = 0

        class Counting(FakeNtpClient):
            def request(self, *a, **kw):
                nonlocal calls
                calls += 1
                return FakeNtpResponse()

        monkeypatch.setattr(ntp_mod.ntplib, 'NTPClient', Counting)
        checker = NtpChecker('pool.test')
        await checker.ensure_fresh()
        await checker.ensure_fresh()  # frisch -> kein zweiter Request
        assert calls == 1
        checker.status = NtpStatus(offset_s=1.0, checked_at=0.0)  # uralt
        await checker.ensure_fresh()
        assert calls == 2


@pytest.fixture
def manager(cfg, store, client, monitor, tmp_path, monkeypatch):
    """TimerManager mit gemocktem NTP und schnellem Poll-Intervall."""
    monkeypatch.setattr(timers_mod, 'POLL_INTERVAL_S', 0.01)

    async def fake_check(self):
        self.status = NtpStatus(offset_s=0.0, checked_at=1.0)
        return self.status

    monkeypatch.setattr(NtpChecker, 'check', fake_check)
    events = []
    mgr = TrackedTimerManager(
        cfg,
        store,
        client,
        monitor,
        path=tmp_path / 'timers.json',
        on_event=lambda job, event: events.append((job.id, event)),
    )
    mgr.events = events
    return mgr


def soon(**kw) -> datetime:
    return datetime.now().astimezone() + timedelta(**kw)


class TestTimerCrud:
    def test_add_uses_config_defaults(self, manager, cfg):
        job = manager.add('zdf', 'Sendung', soon(minutes=5), soon(minutes=50))
        assert job.pre_pad_s == cfg.pre_pad_s
        assert job.post_pad_s == cfg.post_pad_s
        assert manager.jobs[job.id].title == 'Sendung'

    def test_add_validates_channel(self, manager):
        with pytest.raises(KeyError):
            manager.add('gibtsnicht', 'x', soon(), soon(minutes=1))

    def test_persistence_roundtrip(self, manager, cfg, store, client, monitor):
        job = manager.add('zdf', 'Persistent', soon(minutes=5), soon(minutes=50))
        reloaded = TimerManager(cfg, store, client, monitor, path=manager.path)
        assert reloaded.jobs[job.id].title == 'Persistent'

    def test_remove(self, manager):
        job = manager.add('zdf', 'Weg', soon(minutes=5), soon(minutes=50))
        manager.remove(job.id)
        assert job.id not in manager.jobs
        with pytest.raises(KeyError):
            manager.remove(job.id)

    def test_remove_cancels_running_task(self, manager):
        job = manager.add('zdf', 'Läuft', soon(minutes=5), soon(minutes=50))

        async def scenario():
            task = asyncio.create_task(asyncio.sleep(60))
            manager._running_tasks[job.id] = task
            manager.remove(job.id)
            await asyncio.sleep(0)
            assert task.cancelled()

        asyncio.run(scenario())

    def test_list_sorted_by_start(self, manager):
        late = manager.add('zdf', 'Spät', soon(hours=2), soon(hours=3))
        early = manager.add('ard', 'Früh', soon(hours=1), soon(hours=2))
        assert [j.id for j in manager.list_jobs()] == [early.id, late.id]

    def test_now_applies_ntp_offset(self, manager):
        manager.ntp.status = NtpStatus(offset_s=3600.0, checked_at=1.0)
        delta = manager.now() - datetime.now().astimezone()
        assert 3590 < delta.total_seconds() < 3610


class TestTimerRun:
    async def run_until(self, manager, predicate, timeout=5.0):
        stop = asyncio.Event()
        task = asyncio.create_task(manager.run(stop))
        try:
            async with asyncio.timeout(timeout):
                while not predicate():
                    await asyncio.sleep(0.02)
        finally:
            stop.set()
            await task

    async def test_due_job_records_and_completes(self, manager, cdn, monkeypatch):
        """Fälliger Timer: Aufnahme + Rückwärts-Extend + Export laufen durch."""
        recorded = {}

        class FakeRecorder:
            def __init__(self, session, *a, **kw):
                recorded['session'] = session

            async def run(self, duration_s=None):
                recorded['ran'] = True

        async def fake_extend(session, *a, **kw):
            recorded['extended'] = kw.get('to_time')
            return {}

        async def fake_export(session, *a, **kw):
            recorded['exported'] = True

        monkeypatch.setattr(timers_mod, 'LiveRecorder', FakeRecorder)
        monkeypatch.setattr(timers_mod, 'extend_back', fake_extend)
        monkeypatch.setattr(timers_mod, 'export_session', fake_export)

        job = manager.add(
            'zdf', 'Jetzt', soon(seconds=-30), soon(seconds=1), pre_pad_s=0, post_pad_s=0
        )
        await self.run_until(manager, lambda: job.state == 'done')
        assert recorded['ran'] and recorded['exported']
        assert job.session_id == recorded['session'].id
        assert ('started' in [e for _, e in manager.events]) and (
            'done' in [e for _, e in manager.events]
        )

    async def test_extend_error_is_tolerated(self, manager, monkeypatch):
        from mediathek_capture.recorder.extend import ExtendError

        class FakeRecorder:
            def __init__(self, *a, **kw):
                pass

            async def run(self, duration_s=None):
                pass

        async def failing_extend(*a, **kw):
            raise ExtendError('kein Schema')

        async def fake_export(*a, **kw):
            pass

        monkeypatch.setattr(timers_mod, 'LiveRecorder', FakeRecorder)
        monkeypatch.setattr(timers_mod, 'extend_back', failing_extend)
        monkeypatch.setattr(timers_mod, 'export_session', fake_export)
        job = manager.add('zdf', 'X', soon(seconds=-5), soon(seconds=1), pre_pad_s=0, post_pad_s=0)
        await self.run_until(manager, lambda: job.state == 'done')

    async def test_resume_uses_existing_session(self, manager, store, channel, monkeypatch):
        from tests.test_session_store import make_session

        existing = make_session(store, channel, title='Resume')
        used = {}

        class FakeRecorder:
            def __init__(self, session, *a, **kw):
                used['session'] = session

            async def run(self, duration_s=None):
                pass

        async def noop(*a, **kw):
            return {}

        monkeypatch.setattr(timers_mod, 'LiveRecorder', FakeRecorder)
        monkeypatch.setattr(timers_mod, 'extend_back', noop)
        monkeypatch.setattr(timers_mod, 'export_session', noop)
        job = manager.add(
            'zdf', 'Resume', soon(seconds=-5), soon(seconds=1), pre_pad_s=0, post_pad_s=0
        )
        job.session_id = existing.id
        await self.run_until(manager, lambda: job.state == 'done')
        assert used['session'].id == existing.id

    async def test_failing_job_marked_failed(self, manager, monkeypatch):
        class Boom:
            def __init__(self, *a, **kw):
                raise RuntimeError('kaputt')

        monkeypatch.setattr(timers_mod, 'LiveRecorder', Boom)
        job = manager.add(
            'zdf', 'Fehler', soon(seconds=-5), soon(seconds=1), pre_pad_s=0, post_pad_s=0
        )
        await self.run_until(manager, lambda: job.state == 'failed')
        assert 'failed' in [e for _, e in manager.events]

    async def test_no_video_rendition_fails(self, manager, cdn, monkeypatch):
        async def no_video(*a, **kw):
            class Empty:
                def video_by_quality(self, q):
                    return None

            return Empty()

        monkeypatch.setattr(timers_mod, 'load_master', no_video)
        job = manager.add(
            'zdf', 'Leer', soon(seconds=-5), soon(seconds=1), pre_pad_s=0, post_pad_s=0
        )
        await self.run_until(manager, lambda: job.state == 'failed')

    async def test_past_job_is_missed(self, manager):
        job = manager.add(
            'zdf', 'Verpasst', soon(hours=-3), soon(hours=-2), pre_pad_s=0, post_pad_s=0
        )
        await self.run_until(manager, lambda: job.state == 'missed')
        assert 'missed' in [e for _, e in manager.events]

    async def test_recover_requeues_running_jobs(self, manager):
        job = manager.add('zdf', 'Unterbrochen', soon(hours=1), soon(hours=2))
        job.state = 'running'
        manager.save()
        manager._recover()
        assert job.state == 'scheduled'

    async def test_ntp_warning_is_logged(self, manager, monkeypatch, caplog):
        async def big_offset(self):
            self.status = NtpStatus(offset_s=10.0, checked_at=1.0)
            return self.status

        monkeypatch.setattr(NtpChecker, 'check', big_offset)
        stop = asyncio.Event()
        stop.set()  # Schleife sofort beenden, nur Startsequenz testen
        with caplog.at_level('WARNING'):
            await manager.run(stop)
        assert any('weicht' in r.message for r in caplog.records)

    async def test_cancelled_running_job_is_rescheduled(self, manager, monkeypatch):
        started = asyncio.Event()

        class SlowRecorder:
            def __init__(self, *a, **kw):
                pass

            async def run(self, duration_s=None):
                started.set()
                await asyncio.sleep(60)

        monkeypatch.setattr(timers_mod, 'LiveRecorder', SlowRecorder)
        job = manager.add(
            'zdf', 'Langsam', soon(seconds=-5), soon(minutes=10), pre_pad_s=0, post_pad_s=0
        )
        stop = asyncio.Event()
        task = asyncio.create_task(manager.run(stop))
        await asyncio.wait_for(started.wait(), timeout=5)
        stop.set()  # bricht laufende Jobs ab
        await task
        await asyncio.sleep(0.05)
        assert job.state == 'scheduled'  # wieder eingeplant statt verloren


class FakePower:
    """Zeichnet die vom TimerManager gemeldeten Energie-Ereignisse auf."""

    def __init__(self):
        self.calls = []

    def timers_changed(self, next_start):
        self.calls.append(('timers', next_start))

    def recording_started(self, job_id):
        self.calls.append(('rec_start', job_id))

    def recording_stopped(self, job_id):
        self.calls.append(('rec_stop', job_id))


@pytest.fixture
def powered_manager(manager):
    from typing import cast

    from mediathek_capture.power.manager import PowerManager

    power = FakePower()
    manager.power = cast(PowerManager, power)
    return manager, power


class TestPowerIntegration:
    def test_add_reports_next_recording_start(self, powered_manager):
        manager, power = powered_manager
        start = soon(hours=2)
        job = manager.add('zdf', 'Sendung', start, soon(hours=3))
        kind, next_start = power.calls[-1]
        assert kind == 'timers'
        assert next_start == start - timedelta(seconds=job.pre_pad_s)

    def test_earliest_scheduled_job_wins(self, powered_manager):
        manager, power = powered_manager
        manager.add('zdf', 'Spät', soon(hours=4), soon(hours=5), pre_pad_s=0)
        early = soon(hours=1)
        manager.add('ard', 'Früh', early, soon(hours=2), pre_pad_s=0)
        assert power.calls[-1] == ('timers', early)

    def test_remove_reports_none(self, powered_manager):
        manager, power = powered_manager
        job = manager.add('zdf', 'Weg', soon(hours=1), soon(hours=2))
        manager.remove(job.id)
        assert power.calls[-1] == ('timers', None)

    async def test_run_job_reports_recording_lifecycle(self, powered_manager, monkeypatch):
        manager, power = powered_manager

        class FakeRecorder:
            def __init__(self, *a, **kw):
                pass

            async def run(self, duration_s=None):
                pass

        async def noop(*a, **kw):
            return {}

        monkeypatch.setattr(timers_mod, 'LiveRecorder', FakeRecorder)
        monkeypatch.setattr(timers_mod, 'extend_back', noop)
        monkeypatch.setattr(timers_mod, 'export_session', noop)
        job = manager.add(
            'zdf', 'Jetzt', soon(seconds=-5), soon(seconds=1), pre_pad_s=0, post_pad_s=0
        )
        runner = TestTimerRun()
        await runner.run_until(manager, lambda: job.state == 'done')
        events = [c for c in power.calls if c[0].startswith('rec_')]
        assert events == [('rec_start', job.id), ('rec_stop', job.id)]
        assert ('timers', None) in power.calls  # kein Timer mehr anstehend

    async def test_resume_launches_due_job_immediately(self, powered_manager, monkeypatch):
        """Während des Suspends fällig gewordener Timer startet beim Resume sofort."""
        manager, _power = powered_manager
        ran = asyncio.Event()

        class FakeRecorder:
            def __init__(self, *a, **kw):
                pass

            async def run(self, duration_s=None):
                ran.set()

        async def noop(*a, **kw):
            return {}

        monkeypatch.setattr(timers_mod, 'LiveRecorder', FakeRecorder)
        monkeypatch.setattr(timers_mod, 'extend_back', noop)
        monkeypatch.setattr(timers_mod, 'export_session', noop)
        ntp_checks = []
        original_check = NtpChecker.check

        async def counting_check(self):
            ntp_checks.append(True)
            return await original_check(self)

        monkeypatch.setattr(NtpChecker, 'check', counting_check)
        manager.ntp.status = NtpStatus(offset_s=0.0, checked_at=1e12)  # frisch genug
        job = manager.add(
            'zdf', 'Fällig', soon(seconds=-5), soon(minutes=5), pre_pad_s=0, post_pad_s=0
        )
        await manager.on_system_resume()
        assert ntp_checks  # checked_at-Reset erzwingt die NTP-Prüfung
        await asyncio.wait_for(ran.wait(), timeout=5)
        assert job.id in manager._running_tasks or job.state in ('running', 'done')
        for task in list(manager._running_tasks.values()):
            task.cancel()


class TestTimersPath:
    def test_default_path_is_in_data_dir(self):
        assert timers_mod.timers_path().name == 'timers.json'


class TestFutureJobStaysScheduled:
    async def test_future_job_not_launched(self, manager):
        job = manager.add('zdf', 'Zukunft', soon(hours=2), soon(hours=3))
        stop = asyncio.Event()
        task = asyncio.create_task(manager.run(stop))
        await asyncio.sleep(0.1)  # einige Poll-Iterationen
        stop.set()
        await task
        assert job.state == 'scheduled'
        assert job.id not in manager._running_tasks
