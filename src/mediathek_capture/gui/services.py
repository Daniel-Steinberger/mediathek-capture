"""Gemeinsame Dienste der GUI: HTTP, Sessions, EPG-Cache, Timer, Aufnahmen."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from ..config import AppConfig, load_config, save_config
from ..epg.cache import EpgCache
from ..hls.playlist import load_master, pick_renditions
from ..models import Channel, RecordingSession
from ..net import ConnectivityMonitor, make_client
from ..power.manager import create_power_manager
from ..preview.cache import TimeshiftCache, seed_from_cache
from ..recorder.live import LiveRecorder
from ..recorder.past import record_from_past
from ..recorder.session import SessionStore
from ..scheduler.timers import TimerManager
from ..storage.paths import cache_dir

log = logging.getLogger(__name__)


class AppServices(QObject):
    """Lebt so lange wie die Anwendung; besitzt Client, Stores und Manager."""

    connectivity_changed = Signal(bool)
    recording_progress = Signal(str, str, int, int)  # session_id, kind, done, total
    recording_finished = Signal(str)  # session_id
    timer_event = Signal(str, str)  # job_id, event
    power_status_changed = Signal(str)  # Kurztext für die Statusbar

    def __init__(self) -> None:
        super().__init__()
        self.cfg: AppConfig = load_config()
        self.client = make_client(self.cfg.connect_timeout_s, self.cfg.read_timeout_s)
        self.monitor = ConnectivityMonitor(self.client)
        self.monitor.on_state_change.append(self.connectivity_changed.emit)
        self.store = SessionStore(self.cfg.recordings_path)
        self.epg_cache = EpgCache(cache_dir() / 'epg.sqlite', self.cfg.epg_ttl_s)
        self.timeshift_cache = TimeshiftCache(cache_dir() / 'timeshift-cache')
        self.power = create_power_manager(self.cfg)
        self.power.on_status_changed.append(
            lambda: self.power_status_changed.emit(self.power.summary())
        )
        self.timer_manager = TimerManager(
            self.cfg,
            self.store,
            self.client,
            self.monitor,
            on_event=lambda job, event: self.timer_event.emit(job.id, event),
            power=self.power,
        )
        self.power.on_resume.append(self.timer_manager.on_system_resume)
        self._recorders: dict[str, LiveRecorder] = {}
        self._recorder_tasks: set[asyncio.Task] = set()
        self._timer_stop = asyncio.Event()
        self._timer_task: asyncio.Task | None = None
        self._power_task: asyncio.Task | None = None

    def set_timeshift_cache(self, enabled: bool) -> None:
        """Timeshift-Cache umschalten und in der Konfiguration persistieren."""
        self.cfg.timeshift_cache = enabled
        save_config(self.cfg)

    def set_timeshift_zoom(self, enabled: bool) -> None:
        """Zoom-Ausschnitt umschalten und in der Konfiguration persistieren."""
        self.cfg.timeshift_zoom = enabled
        save_config(self.cfg)

    def timeshift_dir(self, channel_id: str) -> Path:
        """Ablage der (winzigen) Timeshift-Playlists eines Senders."""
        return cache_dir() / 'timeshift' / channel_id

    def start_background(self) -> None:
        """Timer-Daemon und Energieverwaltung innerhalb der GUI starten."""
        self._timer_task = asyncio.create_task(self.timer_manager.run(self._timer_stop))
        self._power_task = asyncio.create_task(self.power.start())

    async def shutdown(self) -> None:
        self._timer_stop.set()
        for recorder in list(self._recorders.values()):
            recorder.stop()
        if self._timer_task:
            self._timer_task.cancel()
        await self.power.aclose()
        self.epg_cache.close()
        await self.client.aclose()

    # --- Sofort-Aufnahmen (Button "Aufnehmen") ---

    def is_recording(self, session_id: str) -> bool:
        return session_id in self._recorders

    async def start_recording(
        self,
        channel: Channel,
        quality: str = 'best',
        audio_language: str | None = None,
        title: str | None = None,
    ) -> RecordingSession:
        master = await load_master(self.client, self.monitor, channel.master_url)
        video, audio = pick_renditions(master, quality, audio_language)
        session = self.store.create(
            channel,
            title or f'{channel.name} {datetime.now().astimezone():%Y-%m-%d %H:%M}',
            channel.master_url,
            video,
            audio,
        )
        recorder = self._make_recorder(session)
        self.power.recording_started(session.id)

        async def _run() -> None:
            try:
                await recorder.run()
            finally:
                self._finish_recording(session.id)

        self._spawn_recorder_task(_run())
        return session

    async def start_past_recording(
        self,
        channel: Channel,
        start: datetime,
        end: datetime | None = None,
        quality: str = 'best',
        audio_language: str | None = None,
        title: str | None = None,
    ) -> RecordingSession:
        """Aufnahme mit Startpunkt in der Vergangenheit (per CDN-Probing).

        Liegt auch das Ende in der Vergangenheit, wird rein historisch
        geladen; sonst läuft ab jetzt der LiveRecorder und der Anfang wird
        nach Aufnahmeende rückwirkend ergänzt.
        """
        master = await load_master(self.client, self.monitor, channel.master_url)
        video, audio = pick_renditions(master, quality, audio_language)
        session = self.store.create(
            channel,
            title or f'{channel.name} {start:%Y-%m-%d %H:%M}',
            channel.master_url,
            video,
            audio,
            target_start=start,
            target_end=end,
        )
        if self.cfg.timeshift_cache:
            seed_from_cache(
                self.timeshift_cache,
                session,
                self.store,
                start,
                end or datetime.now().astimezone(),
            )
        self.power.recording_started(session.id)

        async def _run() -> None:
            try:
                await record_from_past(
                    session,
                    self.store,
                    self.client,
                    self.monitor,
                    self.cfg,
                    make_recorder=self._make_recorder,
                    on_progress=lambda kind, done, total: self.recording_progress.emit(
                        session.id, kind, done, total
                    ),
                )
            finally:
                self._finish_recording(session.id)

        self._spawn_recorder_task(_run())
        return session

    def _make_recorder(self, session: RecordingSession) -> LiveRecorder:
        recorder = LiveRecorder(
            session,
            self.store,
            self.client,
            self.monitor,
            self.cfg,
            on_progress=lambda kind, done, total: self.recording_progress.emit(
                session.id, kind, done, total
            ),
        )
        self._recorders[session.id] = recorder
        return recorder

    def _finish_recording(self, session_id: str) -> None:
        self._recorders.pop(session_id, None)
        self.power.recording_stopped(session_id)
        self.recording_finished.emit(session_id)

    def _spawn_recorder_task(self, coro: Coroutine[Any, Any, None]) -> None:
        # Referenz halten, sonst kann der GC den laufenden Task einsammeln
        task = asyncio.create_task(coro)
        self._recorder_tasks.add(task)
        task.add_done_callback(self._recorder_tasks.discard)

    def stop_recording(self, session_id: str) -> None:
        recorder = self._recorders.get(session_id)
        if recorder:
            recorder.stop()


def run_bg(
    coro: Coroutine[Any, Any, object],
    error_cb: Callable[[str], None] | None = None,
) -> asyncio.Task[object | None]:
    """Coroutine als Task starten; Fehler loggen und optional melden."""

    async def wrapper() -> object | None:
        try:
            return await coro
        except Exception as e:  # GUI soll weiterleben
            log.exception('Hintergrund-Task fehlgeschlagen')
            if error_cb:
                error_cb(str(e))

    return asyncio.create_task(wrapper())
