"""Tests für die Inhibit-Backends und den SleepInhibitor (kein echter D-Bus)."""

import asyncio
import os
from types import SimpleNamespace
from typing import ClassVar, cast

import pytest
from dbus_fast import Message, MessageType

from mediathek_capture.power import backend as backend_mod
from mediathek_capture.power.backend import (
    FdLock,
    LogindBackend,
    SessionPmBackend,
    SubprocessInhibitBackend,
    detect_xfce,
)
from mediathek_capture.power.inhibit import SleepInhibitor
from tests.conftest import FakeInhibitBackend


class FakeReply:
    def __init__(self, message_type=MessageType.METHOD_RETURN, body=None, unix_fds=None):
        self.message_type = message_type
        self.body = body if body is not None else []
        self.unix_fds = unix_fds if unix_fds is not None else []


class FakeBus:
    instances: ClassVar[list['FakeBus']] = []

    def __init__(self, bus_address=None, bus_type=None, negotiate_unix_fd=False):
        self.bus_type = bus_type
        self.negotiate_unix_fd = negotiate_unix_fd
        self.calls = []
        self.handlers = []
        self.replies = []
        FakeBus.instances.append(self)

    async def connect(self):
        return self

    async def call(self, msg):
        self.calls.append(msg)
        return self.replies.pop(0) if self.replies else FakeReply()

    def add_message_handler(self, fn):
        self.handlers.append(fn)


async def bus_of(backend) -> FakeBus:
    return cast(FakeBus, await backend._ensure_bus())


@pytest.fixture
def fake_buses(monkeypatch):
    """Ersetzt dbus_fast.aio.MessageBus; liefert die Liste erzeugter Busse."""
    FakeBus.instances.clear()
    monkeypatch.setattr(backend_mod, 'MessageBus', FakeBus)
    return FakeBus.instances


def signal_msg(body, member='PrepareForSleep', iface='org.freedesktop.login1.Manager'):
    return cast(
        Message,
        SimpleNamespace(message_type=MessageType.SIGNAL, interface=iface, member=member, body=body),
    )


class TestDetectXfce:
    def test_xfce_detected(self):
        assert detect_xfce({'XDG_CURRENT_DESKTOP': 'XFCE'})
        assert detect_xfce({'XDG_CURRENT_DESKTOP': 'ubuntu:xfce'})

    def test_other_or_missing(self):
        assert not detect_xfce({'XDG_CURRENT_DESKTOP': 'GNOME'})
        assert not detect_xfce({})

    def test_default_uses_environ(self, monkeypatch):
        monkeypatch.setenv('XDG_CURRENT_DESKTOP', 'XFCE')
        assert detect_xfce()


class TestLogindBackend:
    async def test_take_returns_fd_lock_and_release_closes(self, fake_buses):
        r, w = os.pipe()
        try:
            b = LogindBackend()
            bus_holder = []

            async def prime():
                # Bus entsteht erst beim ersten take; Reply vorher einstellen
                bus = await bus_of(b)
                bus_holder.append(bus)
                bus.replies.append(FakeReply(body=[0], unix_fds=[w]))

            await prime()
            lock = await b.take('sleep', 'test')
            assert lock.fd == w
            call = bus_holder[0].calls[-1]
            assert call.member == 'Inhibit'
            assert call.body == ['sleep', 'mediathek-capture', 'test', 'block']
            await lock.release()
            with pytest.raises(OSError):
                os.fstat(w)
            await lock.release()  # zweite Freigabe ist ein No-op
        finally:
            os.close(r)

    async def test_bus_created_once_with_fd_negotiation(self, fake_buses):
        b = LogindBackend(mode='delay')
        await b._ensure_bus()
        await b._ensure_bus()
        assert len(fake_buses) == 1
        assert fake_buses[0].negotiate_unix_fd is True

    async def test_error_reply_raises(self, fake_buses):
        b = LogindBackend()
        bus = await bus_of(b)
        bus.replies.append(FakeReply(message_type=MessageType.ERROR, body=['nope']))
        with pytest.raises(RuntimeError, match='logind'):
            await b.take('sleep', 'test')

    async def test_none_reply_raises(self, fake_buses):
        b = LogindBackend()
        bus = await bus_of(b)
        bus.replies.append(None)
        with pytest.raises(RuntimeError, match='logind'):
            await b.take('sleep', 'test')

    async def test_subscribe_adds_match_once_and_dispatches(self, fake_buses):
        b = LogindBackend()
        got = []

        async def cb1(going_down):
            got.append(('cb1', going_down))

        async def cb2(going_down):
            got.append(('cb2', going_down))

        await b.subscribe_prepare_for_sleep(cb1)
        await b.subscribe_prepare_for_sleep(cb2)
        bus = fake_buses[0]
        add_matches = [c for c in bus.calls if c.member == 'AddMatch']
        assert len(add_matches) == 1 and len(bus.handlers) == 1

        bus.handlers[0](signal_msg([True]))
        await asyncio.sleep(0)
        assert got == [('cb1', True), ('cb2', True)]

    async def test_unrelated_messages_ignored(self, fake_buses):
        b = LogindBackend()

        async def cb(going_down):
            raise AssertionError('darf nicht feuern')

        await b.subscribe_prepare_for_sleep(cb)
        handler = fake_buses[0].handlers[0]
        handler(signal_msg([True], member='SessionNew'))
        handler(signal_msg([True], iface='org.freedesktop.DBus'))
        handler(
            cast(
                Message,
                SimpleNamespace(
                    message_type=MessageType.METHOD_RETURN,
                    interface='org.freedesktop.login1.Manager',
                    member='PrepareForSleep',
                    body=[True],
                ),
            )
        )
        await asyncio.sleep(0)


class TestFdLock:
    async def test_negative_fd_is_noop(self):
        await FdLock(-1).release()


class TestSubprocessBackend:
    @pytest.fixture
    def fake_inhibit_bin(self, tmp_path, monkeypatch):
        def install(script: str) -> None:
            exe = tmp_path / 'systemd-inhibit'
            exe.write_text(f'#!/bin/sh\n{script}\n')
            exe.chmod(0o755)
            monkeypatch.setenv('PATH', str(tmp_path), prepend=':')

        return install

    async def test_take_and_release_terminates(self, fake_inhibit_bin):
        fake_inhibit_bin('sleep 60')
        lock = await SubprocessInhibitBackend().take('sleep', 'test')
        assert lock.proc.returncode is None
        await lock.release()
        assert lock.proc.returncode is not None

    async def test_release_after_exit(self, fake_inhibit_bin):
        fake_inhibit_bin('exit 0')
        lock = await SubprocessInhibitBackend().take('sleep', 'test')
        await lock.proc.wait()
        await lock.release()  # kein terminate nötig
        assert lock.proc.returncode == 0


class TestSessionPmBackend:
    async def test_take_and_uninhibit_cycle(self, fake_buses):
        b = SessionPmBackend()
        bus = await bus_of(b)
        bus.replies.append(FakeReply(body=[42]))
        lock = await b.take('sleep', 'test')
        assert lock.cookie == 42
        assert bus.calls[-1].member == 'Inhibit'
        await lock.release()
        assert bus.calls[-1].member == 'UnInhibit'
        assert bus.calls[-1].body == [42]
        assert len(fake_buses) == 1  # Bus wird wiederverwendet

    async def test_error_reply_raises(self, fake_buses):
        b = SessionPmBackend()
        bus = await bus_of(b)
        bus.replies.append(FakeReply(message_type=MessageType.ERROR, body=['kein xfpm']))
        with pytest.raises(RuntimeError, match='Session-PM'):
            await b.take('sleep', 'test')

    async def test_none_reply_raises(self, fake_buses):
        b = SessionPmBackend()
        bus = await bus_of(b)
        bus.replies.append(None)
        with pytest.raises(RuntimeError, match='Session-PM'):
            await b.take('sleep', 'test')


class FailingLock:
    async def release(self):
        raise RuntimeError('Freigabe kaputt')


class FailingReleaseBackend(FakeInhibitBackend):
    async def take(self, what, why):
        self.taken.append(what)
        return FailingLock()


class TestSleepInhibitor:
    async def test_refcount_two_reasons_one_lock(self):
        b = FakeInhibitBackend()
        inh = SleepInhibitor([b])
        await inh.add('recording:a')
        await inh.add('timer-pending')
        assert b.taken == ['sleep'] and inh.active
        assert inh.reasons == {'recording:a', 'timer-pending'}
        await inh.remove('recording:a')
        assert inh.active and b.released == []
        await inh.remove('timer-pending')
        assert not inh.active and b.released == ['sleep']

    async def test_remove_unknown_reason_is_noop(self):
        b = FakeInhibitBackend()
        inh = SleepInhibitor([b])
        await inh.remove('gibtsnicht')
        assert not inh.active and b.taken == []

    async def test_lid_flag_takes_second_lock(self):
        b = FakeInhibitBackend()
        inh = SleepInhibitor([b], inhibit_lid=True)
        await inh.add('x')
        assert b.taken == ['sleep', 'handle-lid-switch']
        await inh.remove('x')
        assert sorted(b.released) == ['handle-lid-switch', 'sleep']

    async def test_session_backend_taken_additionally(self):
        b, sess = FakeInhibitBackend(), FakeInhibitBackend()
        inh = SleepInhibitor([b], session_backend=sess)
        assert inh.uses_session_pm
        await inh.add('x')
        assert b.taken == ['sleep'] and sess.taken == ['sleep']
        assert inh.backends_ok

    async def test_session_backend_failure_logged_not_fatal(self, caplog):
        b, sess = FakeInhibitBackend(), FakeInhibitBackend(fail=True)
        inh = SleepInhibitor([b], session_backend=sess)
        with caplog.at_level('WARNING'):
            await inh.add('x')
        assert inh.active and not inh.backends_ok
        assert any('Session-PM' in r.message for r in caplog.records)

    async def test_fallback_chain(self, caplog):
        broken, ok = FakeInhibitBackend(fail=True), FakeInhibitBackend()
        inh = SleepInhibitor([broken, ok])
        with caplog.at_level('WARNING'):
            await inh.add('x')
        assert ok.taken == ['sleep'] and inh.active and inh.backends_ok
        assert any('fake' in r.message for r in caplog.records)

    async def test_all_backends_fail_then_recover(self):
        b = FakeInhibitBackend(fail=True)
        inh = SleepInhibitor([b])
        await inh.add('x')
        assert not inh.active and not inh.backends_ok
        b.fail = False
        await inh.add('y')  # neuer Grund versucht es erneut
        assert inh.active and inh.backends_ok

    async def test_hold_contextmanager(self):
        b = FakeInhibitBackend()
        inh = SleepInhibitor([b])
        async with inh.hold('aufnahme'):
            assert inh.active
        assert not inh.active

    async def test_clear_releases_everything(self):
        b = FakeInhibitBackend()
        inh = SleepInhibitor([b])
        await inh.add('x')
        await inh.clear()
        assert not inh.active and inh.reasons == set()

    async def test_release_error_is_tolerated(self, caplog):
        inh = SleepInhibitor([FailingReleaseBackend()])
        await inh.add('x')
        with caplog.at_level('WARNING'):
            await inh.remove('x')
        assert not inh.active
        assert any('Freigabe' in r.message for r in caplog.records)
