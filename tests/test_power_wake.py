"""Tests für den WakeScheduler (PrepareForSleep-Sequenzen, RTC-Alarm-Kommando)."""

from typing import cast

import pytest

from mediathek_capture.power.backend import LogindBackend
from mediathek_capture.power.wake import WakeScheduler, probe_command, probe_wake_command
from tests.conftest import FakeInhibitBackend


class FakeDelayBackend(FakeInhibitBackend):
    """Delay-Backend mit PrepareForSleep-Abo (Signatur wie LogindBackend)."""

    mode = 'delay'

    def __init__(self, fail=False):
        super().__init__(fail=fail)
        self.sleep_callbacks = []

    async def subscribe_prepare_for_sleep(self, cb):
        self.sleep_callbacks.append(cb)


class FakeRtcwake:
    """Aufwach-Kommando durch ein Skript ersetzen, das seine Argumente loggt."""

    def __init__(self, tmp_path):
        self.args_file = tmp_path / 'args'
        self._tmp = tmp_path

    def __call__(self, script: str | None = None) -> str:
        exe = self._tmp / 'rtcwake'
        exe.write_text(f'#!/bin/sh\n{script or f"echo $@ >> {self.args_file}"}\n')
        exe.chmod(0o755)
        return f'{exe} -m no -t {{epoch}}'


@pytest.fixture
def fake_rtcwake(tmp_path):
    return FakeRtcwake(tmp_path)


def make_scheduler(
    template: str, epoch: int | None = 4200
) -> tuple[WakeScheduler, FakeDelayBackend]:
    backend = FakeDelayBackend()
    ws = WakeScheduler(cast(LogindBackend, backend), lambda: epoch, template)
    return ws, backend


class TestProbe:
    def test_probe_command_strips_sudo_and_args(self):
        assert probe_command('sudo -n /usr/sbin/rtcwake -m no -t {epoch}') == [
            'sudo',
            '-n',
            '/usr/sbin/rtcwake',
            '--version',
        ]
        assert probe_command('/bin/eigenes-skript {epoch}') == ['/bin/eigenes-skript', '--version']
        # degeneriertes Template ohne Binary: kein Absturz
        assert probe_command('sudo -n') == ['sudo', '-n', '--version']

    async def test_probe_ok(self, fake_rtcwake):
        template = fake_rtcwake('exit 0')
        assert await probe_wake_command(template) is True

    async def test_probe_failing_command(self, fake_rtcwake):
        template = fake_rtcwake('exit 1')
        assert await probe_wake_command(template) is False

    async def test_probe_missing_binary(self, tmp_path):
        assert await probe_wake_command(f'{tmp_path}/gibtsnicht -t {{epoch}}') is False

    async def test_probe_updates_scheduler_state(self, fake_rtcwake):
        ws, _ = make_scheduler(fake_rtcwake('exit 0'))
        assert ws.wake_ok is None
        assert await ws.probe() is True
        assert ws.wake_ok is True


class TestWakeScheduler:
    def test_requires_delay_backend(self):
        block = FakeDelayBackend()
        block.mode = 'block'
        with pytest.raises(ValueError, match='delay'):
            WakeScheduler(cast(LogindBackend, block), lambda: None, 'x {epoch}')

    async def test_start_takes_lock_and_subscribes(self, fake_rtcwake):
        ws, backend = make_scheduler(fake_rtcwake())
        await ws.start()
        assert backend.taken == ['sleep']
        assert backend.sleep_callbacks == [ws._on_prepare_for_sleep]

    async def test_suspend_sets_alarm_and_releases_lock(self, fake_rtcwake):
        ws, backend = make_scheduler(fake_rtcwake(), epoch=4200)
        await ws.start()
        await ws._on_prepare_for_sleep(True)
        assert backend.released == ['sleep']
        assert '-m no -t 4200' in fake_rtcwake.args_file.read_text()

    async def test_suspend_without_pending_timer_sets_no_alarm(self, fake_rtcwake, caplog):
        ws, backend = make_scheduler(fake_rtcwake(), epoch=None)
        await ws.start()
        with caplog.at_level('INFO'):
            await ws._on_prepare_for_sleep(True)
        assert backend.released == ['sleep']
        assert not fake_rtcwake.args_file.exists()
        assert any('kein RTC-Alarm' in r.message for r in caplog.records)

    async def test_double_suspend_signal_is_safe(self, fake_rtcwake):
        ws, backend = make_scheduler(fake_rtcwake())
        await ws.start()
        await ws._on_prepare_for_sleep(True)
        await ws._on_prepare_for_sleep(True)  # Lock schon weg, Alarm erneut ok
        assert backend.released == ['sleep']

    async def test_resume_retakes_lock_and_fires_callbacks(self, fake_rtcwake):
        ws, backend = make_scheduler(fake_rtcwake())
        resumed = []

        async def on_resume():
            resumed.append(True)

        ws.on_resume.append(on_resume)
        await ws.start()
        await ws._on_prepare_for_sleep(True)
        await ws._on_prepare_for_sleep(False)
        assert backend.taken == ['sleep', 'sleep']
        assert resumed == [True]

    async def test_resume_without_prior_suspend_keeps_lock(self, fake_rtcwake):
        ws, backend = make_scheduler(fake_rtcwake())
        resumed = []

        async def on_resume():
            resumed.append(True)

        ws.on_resume.append(on_resume)
        await ws.start()
        await ws._on_prepare_for_sleep(False)
        assert backend.taken == ['sleep']  # nicht doppelt genommen
        assert resumed == [True]

    async def test_failing_alarm_command_is_logged(self, fake_rtcwake, caplog):
        ws, _ = make_scheduler(fake_rtcwake('echo kaputt >&2; exit 1'))
        await ws.start()
        with caplog.at_level('ERROR'):
            await ws._on_prepare_for_sleep(True)
        assert any('kaputt' in r.getMessage() for r in caplog.records)

    async def test_unstartable_alarm_command_is_logged(self, tmp_path, caplog):
        ws, _ = make_scheduler(f'{tmp_path}/gibtsnicht -t {{epoch}}')
        await ws.start()
        with caplog.at_level('ERROR'):
            await ws._on_prepare_for_sleep(True)
        assert any('nicht startbar' in r.message for r in caplog.records)

    async def test_stop_without_lock_is_noop(self, fake_rtcwake):
        ws, backend = make_scheduler(fake_rtcwake())
        await ws.stop()
        assert backend.released == []
