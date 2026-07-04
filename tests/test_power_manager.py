"""Tests für den PowerManager (Modus-Matrix, Status/Summary, Factory)."""

from datetime import datetime, timedelta
from typing import cast

from mediathek_capture.config import AppConfig
from mediathek_capture.power.backend import LogindBackend
from mediathek_capture.power.inhibit import SleepInhibitor
from mediathek_capture.power.manager import PowerManager, create_power_manager
from mediathek_capture.power.wake import WakeScheduler
from tests.conftest import FakeInhibitBackend
from tests.test_power_wake import FakeDelayBackend


def make_pm(mode='inhibit', with_wake=False, **cfg_kw):
    cfg = AppConfig(power_mode=mode, **cfg_kw)
    backend = FakeInhibitBackend()
    wake = None
    delay_backend = None
    if with_wake:
        delay_backend = FakeDelayBackend()
        wake = WakeScheduler(cast(LogindBackend, delay_backend), lambda: None, 'true {epoch}')
    pm = PowerManager(cfg, SleepInhibitor([backend]), wake)
    return pm, backend, delay_backend


async def settle(pm):
    """Geplante Lock-Wechsel abarbeiten lassen."""
    for task in list(pm._tasks):
        await task


def soon(**kw) -> datetime:
    return datetime.now().astimezone() + timedelta(**kw)


class TestModeMatrix:
    async def test_inhibit_recording_holds_lock(self):
        pm, backend, _ = make_pm('inhibit')
        pm.recording_started('s1')
        await settle(pm)
        assert backend.taken == ['sleep']
        pm.recording_stopped('s1')
        await settle(pm)
        assert backend.released == ['sleep']

    async def test_inhibit_timer_pending_holds_lock(self):
        pm, backend, _ = make_pm('inhibit')
        pm.timers_changed(soon(hours=1))
        await settle(pm)
        assert pm.status().reasons == ['timer-pending'] and backend.taken == ['sleep']
        pm.timers_changed(None)
        await settle(pm)
        assert not pm.status().active

    async def test_sleep_wake_timer_does_not_inhibit(self):
        pm, backend, _ = make_pm('sleep_wake', with_wake=True)
        start = soon(hours=2)
        pm.timers_changed(start)
        await settle(pm)
        assert backend.taken == []
        assert pm.next_wake_epoch() == int(start.timestamp()) - 180

    async def test_sleep_wake_recording_still_inhibits(self):
        pm, backend, _ = make_pm('sleep_wake', with_wake=True)
        pm.recording_started('s1')
        await settle(pm)
        assert backend.taken == ['sleep']

    async def test_off_does_nothing(self):
        pm, backend, _ = make_pm('off')
        pm.recording_started('s1')
        pm.recording_stopped('s1')
        pm.timers_changed(soon(hours=1))
        await settle(pm)
        assert backend.taken == [] and pm._tasks == set()

    async def test_next_wake_epoch_none_without_timers(self):
        pm, _, _ = make_pm('sleep_wake', with_wake=True)
        assert pm.next_wake_epoch() is None

    async def test_wake_lead_configurable(self):
        pm, _, _ = make_pm('sleep_wake', with_wake=True, power_wake_lead_s=600)
        start = soon(hours=1)
        pm.timers_changed(start)
        assert pm.next_wake_epoch() == int(start.timestamp()) - 600


class TestLifecycle:
    async def test_start_with_wake_probes_and_notifies(self, tmp_path):
        pm, _, _ = make_pm('sleep_wake', with_wake=True)
        seen = []
        pm.on_status_changed.append(lambda: seen.append(pm.summary()))
        await pm.start()
        assert pm.wake is not None and pm.wake.wake_ok is not None
        assert len(seen) == 1

    async def test_start_without_wake_only_notifies(self):
        pm, _, _ = make_pm('inhibit')
        seen = []
        pm.on_status_changed.append(lambda: seen.append(True))
        await pm.start()
        assert seen == [True]

    async def test_start_settles_pending_lock_changes(self):
        """Daemon-Start: erst Locks übernehmen, dann Status ausgeben."""
        pm, backend, _ = make_pm('inhibit')
        pm.timers_changed(soon(hours=1))
        await pm.start()
        assert backend.taken == ['sleep'] and pm.status().active

    async def test_aclose_releases_everything(self):
        pm, backend, delay = make_pm('sleep_wake', with_wake=True)
        await pm.start()
        pm.recording_started('s1')
        await pm.aclose()
        assert backend.released == ['sleep']
        assert delay is not None and delay.released == ['sleep']

    async def test_resume_forwarded_to_callbacks(self):
        pm, _, _delay = make_pm('sleep_wake', with_wake=True)
        resumed = []

        async def cb():
            resumed.append(True)

        pm.on_resume.append(cb)
        await pm.start()
        assert pm.wake is not None
        await pm.wake._on_prepare_for_sleep(True)
        await pm.wake._on_prepare_for_sleep(False)
        assert resumed == [True]


class TestScheduling:
    def test_without_running_loop_action_is_dropped(self):
        pm, backend, _ = make_pm('inhibit')
        pm.timers_changed(soon(hours=1))  # kein Loop: verworfen, kein Crash
        assert pm._tasks == set() and backend.taken == []

    async def test_guarded_logs_exceptions(self, caplog):
        pm, _, _ = make_pm('inhibit')

        async def boom():
            raise RuntimeError('kaputt')

        with caplog.at_level('ERROR'):
            pm._schedule(boom())
            await settle(pm)
        assert any('Energie-Aktion' in r.message for r in caplog.records)


class TestStatusAndSummary:
    async def test_status_fields(self):
        pm, _, _ = make_pm('inhibit')
        pm.recording_started('s1')
        await settle(pm)
        st = pm.status()
        assert st.mode == 'inhibit' and st.active and st.backends_ok
        assert st.reasons == ['recording:s1'] and st.wake_ok is None
        assert not st.xfce_compat

    def test_summary_off(self):
        pm, _, _ = make_pm('off')
        assert pm.summary() == 'Energieverwaltung: aus'

    async def test_summary_inhibit_active_singular_plural(self):
        pm, _, _ = make_pm('inhibit')
        pm.recording_started('s1')
        await settle(pm)
        assert pm.summary() == '⏻ wachgehalten (1 Grund)'
        pm.timers_changed(soon(hours=1))
        await settle(pm)
        assert pm.summary() == '⏻ wachgehalten (2 Gründe)'

    def test_summary_inhibit_idle(self):
        pm, _, _ = make_pm('inhibit')
        assert pm.summary() == 'Suspend erlaubt'

    async def test_summary_broken_backends(self):
        pm, backend, _ = make_pm('inhibit')
        backend.fail = True
        pm.recording_started('s1')
        await settle(pm)
        assert pm.summary() == 'Suspend erlaubt, Inhibit-Backends gestört'

    async def test_summary_sleep_wake_variants(self):
        pm, _, _ = make_pm('sleep_wake', with_wake=True)
        assert pm.summary() == 'Aufwachen: ungeprüft'
        assert pm.wake is not None
        pm.wake.wake_ok = True
        assert pm.summary() == 'Aufwachen: eingerichtet'
        pm.wake.wake_ok = False
        assert pm.summary() == 'Aufwachen: nicht eingerichtet'
        pm.recording_started('s1')
        await settle(pm)
        assert pm.summary() == '⏻ wachgehalten (1 Grund), Aufwachen: nicht eingerichtet'


class TestFactory:
    def test_inhibit_mode_without_wake(self):
        pm = create_power_manager(AppConfig(power_mode='inhibit', power_xfce_compat='off'))
        assert pm.wake is None and not pm.inhibitor.uses_session_pm

    def test_sleep_wake_mode_creates_wake(self):
        pm = create_power_manager(AppConfig(power_mode='sleep_wake', power_xfce_compat='off'))
        assert pm.wake is not None
        assert pm.wake.next_wake_epoch == pm.next_wake_epoch

    def test_xfce_on_adds_session_backend(self):
        pm = create_power_manager(AppConfig(power_xfce_compat='on'))
        assert pm.inhibitor.uses_session_pm

    def test_xfce_auto_detects_environment(self, monkeypatch):
        monkeypatch.setenv('XDG_CURRENT_DESKTOP', 'XFCE')
        assert create_power_manager(AppConfig()).inhibitor.uses_session_pm
        monkeypatch.setenv('XDG_CURRENT_DESKTOP', 'KDE')
        assert not create_power_manager(AppConfig()).inhibitor.uses_session_pm

    def test_lid_option_passed_through(self):
        pm = create_power_manager(AppConfig(power_inhibit_lid=True, power_xfce_compat='off'))
        assert pm.inhibitor._inhibit_lid
