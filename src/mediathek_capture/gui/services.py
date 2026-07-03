"""Gemeinsame Dienste der GUI: HTTP, Sessions, EPG-Cache, Timer, Aufnahmen."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Any

from PySide6.QtCore import QObject, Signal

from ..config import AppConfig, load_config
from ..epg.cache import EpgCache
from ..hls.playlist import load_master
from ..models import Channel, RecordingSession
from ..net import ConnectivityMonitor, make_client
from ..recorder.live import LiveRecorder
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

    def __init__(self) -> None:
        super().__init__()
        self.cfg: AppConfig = load_config()
        self.client = make_client(self.cfg.connect_timeout_s, self.cfg.read_timeout_s)
        self.monitor = ConnectivityMonitor(self.client)
        self.monitor.on_state_change.append(self.connectivity_changed.emit)
        self.store = SessionStore(self.cfg.recordings_path)
        self.epg_cache = EpgCache(cache_dir() / 'epg.sqlite', self.cfg.epg_ttl_s)
        self.timer_manager = TimerManager(
            self.cfg,
            self.store,
            self.client,
            self.monitor,
            on_event=lambda job, event: self.timer_event.emit(job.id, event),
        )
        self._recorders: dict[str, LiveRecorder] = {}
        self._recorder_tasks: set[asyncio.Task] = set()
        self._timer_stop = asyncio.Event()
        self._timer_task: asyncio.Task | None = None

    def start_background(self) -> None:
        """Timer-Daemon innerhalb der GUI starten."""
        self._timer_task = asyncio.create_task(self.timer_manager.run(self._timer_stop))

    async def shutdown(self) -> None:
        self._timer_stop.set()
        for recorder in list(self._recorders.values()):
            recorder.stop()
        if self._timer_task:
            self._timer_task.cancel()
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
        video = master.video_by_quality(quality)
        audio = (
            master.audio_by_language(audio_language) if video and video.kind == 'video' else None
        )
        if video is None:
            raise RuntimeError('Keine Video-Rendition gefunden')
        session = self.store.create(
            channel,
            title or f'{channel.name} {datetime.now().astimezone():%Y-%m-%d %H:%M}',
            channel.master_url,
            video,
            audio,
        )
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

        async def _run() -> None:
            try:
                await recorder.run()
            finally:
                self._recorders.pop(session.id, None)
                self.recording_finished.emit(session.id)

        # Referenz halten, sonst kann der GC den laufenden Task einsammeln
        task = asyncio.create_task(_run())
        self._recorder_tasks.add(task)
        task.add_done_callback(self._recorder_tasks.discard)
        return session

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
