"""Timer-Aufnahmen: warten, aufnehmen, bei Spätstart automatisch rückwärts
erweitern. Jobs sind persistent (timers.json) und überleben Neustarts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import httpx

from ..channels import get_channel
from ..config import AppConfig
from ..ffmpeg.concat import export_session
from ..hls.playlist import load_master
from ..models import TimerJob
from ..net import ConnectivityMonitor
from ..power.manager import PowerManager
from ..recorder.extend import ExtendError, extend_back
from ..recorder.live import LiveRecorder
from ..recorder.session import SessionStore
from ..storage.paths import atomic_write_text, data_dir
from .ntp import NtpChecker, NtpStatus

log = logging.getLogger(__name__)

POLL_INTERVAL_S = 2.0


def timers_path() -> Path:
    return data_dir() / 'timers.json'


class TimerManager:
    def __init__(
        self,
        cfg: AppConfig,
        store: SessionStore,
        client: httpx.AsyncClient,
        monitor: ConnectivityMonitor,
        path: Path | None = None,
        on_event: Callable[[TimerJob, str], None] | None = None,
        power: PowerManager | None = None,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.client = client
        self.monitor = monitor
        self.path = path or timers_path()
        self.ntp = NtpChecker(cfg.ntp_server)
        self.jobs: dict[str, TimerJob] = {}
        self._running_tasks: dict[str, asyncio.Task] = {}
        self._on_event = on_event or (lambda job, event: None)
        self.power = power
        self.load()
        self.notify_power()

    # --- Persistenz ---

    def load(self) -> None:
        if self.path.exists():
            data = json.loads(self.path.read_text('utf-8'))
            self.jobs = {j['id']: TimerJob(**j) for j in data}
        else:
            self.jobs = {}

    def save(self) -> None:
        data = [j.model_dump(mode='json') for j in self.jobs.values()]
        atomic_write_text(self.path, json.dumps(data, indent=1))
        self.notify_power()

    # --- Energieverwaltung ---

    def notify_power(self) -> None:
        """Nächsten Aufnahmebeginn (inkl. Vorlauf) an den PowerManager melden."""
        if self.power is None:
            return
        starts = [
            j.start - timedelta(seconds=j.pre_pad_s)
            for j in self.jobs.values()
            if j.state == 'scheduled'
        ]
        self.power.timers_changed(min(starts, default=None))

    async def on_system_resume(self) -> None:
        """Nach Suspend-Resume: NTP-Prüfung erzwingen, fällige Timer sofort starten."""
        self.ntp.status = NtpStatus(offset_s=self.ntp.status.offset_s, checked_at=None)
        await self._tick()

    # --- Verwaltung ---

    def add(
        self,
        channel_id: str,
        title: str,
        start: datetime,
        end: datetime,
        pre_pad_s: int | None = None,
        post_pad_s: int | None = None,
        quality: str = 'best',
        audio_language: str | None = None,
        epg_ref: dict | None = None,
    ) -> TimerJob:
        get_channel(channel_id)  # validiert
        job = TimerJob(
            id=uuid.uuid4().hex[:10],
            channel_id=channel_id,
            title=title,
            start=start,
            end=end,
            pre_pad_s=self.cfg.pre_pad_s if pre_pad_s is None else pre_pad_s,
            post_pad_s=self.cfg.post_pad_s if post_pad_s is None else post_pad_s,
            quality=quality,
            audio_language=audio_language,
            epg_ref=epg_ref,
        )
        self.jobs[job.id] = job
        self.save()
        return job

    def remove(self, job_id: str) -> None:
        job = self.jobs.pop(job_id, None)
        if job is None:
            raise KeyError(f'Kein Timer {job_id!r}')
        task = self._running_tasks.pop(job_id, None)
        if task:
            task.cancel()
        self.save()

    def list_jobs(self) -> list[TimerJob]:
        return sorted(self.jobs.values(), key=lambda j: j.start)

    # --- Ausführung ---

    def now(self) -> datetime:
        """Systemzeit, korrigiert um den gemessenen NTP-Offset."""
        return datetime.now().astimezone() + timedelta(seconds=self.ntp.offset_s)

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        """Daemon-Schleife: startet fällige Timer, bis stop_event gesetzt ist."""
        stop_event = stop_event or asyncio.Event()
        await self.ntp.check()
        if self.ntp.status.is_warning(self.cfg.ntp_warn_offset_s):
            log.warning(
                'Systemuhr weicht um %+.1f s ab, Timer rechnen den Offset ein',
                self.ntp.status.offset_s,
            )
        self._recover()

        while not stop_event.is_set():
            await self._tick()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=POLL_INTERVAL_S)
            except asyncio.TimeoutError:
                pass

        for task in self._running_tasks.values():
            task.cancel()

    async def _tick(self) -> None:
        """Eine Evaluationsrunde: fällige Timer starten, verpasste markieren."""
        await self.ntp.ensure_fresh()
        now = self.now()
        for job in list(self.jobs.values()):
            if job.state != 'scheduled' or job.id in self._running_tasks:
                continue
            rec_start = job.start - timedelta(seconds=job.pre_pad_s)
            rec_end = job.end + timedelta(seconds=job.post_pad_s)
            if now >= rec_end:
                job.state = 'missed'
                self.save()
                self._on_event(job, 'missed')
                log.warning('Timer %s (%s) verpasst', job.id, job.title)
            elif now >= rec_start:
                self._launch(job)

    def _recover(self) -> None:
        """Nach Neustart: abgebrochene 'running'-Jobs wieder einplanen."""
        for job in self.jobs.values():
            if job.state == 'running':
                job.state = 'scheduled'
                log.info('Timer %s (%s) war unterbrochen, neu eingeplant', job.id, job.title)
        self.save()

    def _launch(self, job: TimerJob) -> None:
        task = asyncio.create_task(self._run_job(job))
        self._running_tasks[job.id] = task
        task.add_done_callback(lambda t: self._running_tasks.pop(job.id, None))

    async def _run_job(self, job: TimerJob) -> None:
        channel = get_channel(job.channel_id)
        rec_start = job.start - timedelta(seconds=job.pre_pad_s)
        rec_end = job.end + timedelta(seconds=job.post_pad_s)
        log.info('Timer %s: starte Aufnahme %s (%s bis %s)', job.id, job.title, rec_start, rec_end)
        job.state = 'running'
        self.save()
        self._on_event(job, 'started')
        if self.power is not None:
            self.power.recording_started(job.id)

        try:
            if job.session_id:
                # Wiederaufnahme nach Absturz/Neustart
                session = self.store.load(job.session_id)
            else:
                master = await load_master(self.client, self.monitor, channel.master_url)
                video = master.video_by_quality(job.quality)
                audio = (
                    master.audio_by_language(job.audio_language)
                    if video and video.kind == 'video'
                    else None
                )
                if video is None:
                    raise RuntimeError('Keine Video-Rendition gefunden')
                session = self.store.create(
                    channel,
                    job.title,
                    channel.master_url,
                    video,
                    audio,
                    target_start=rec_start,
                    target_end=rec_end,
                    epg_ref=job.epg_ref,
                )
                job.session_id = session.id
                self.save()

            recorder = LiveRecorder(session, self.store, self.client, self.monitor, self.cfg)
            await recorder.run()

            # Spätstart (Daemon lief noch nicht / Netz weg): fehlenden Anfang
            # rückwirkend per Probing laden
            try:
                await extend_back(
                    session,
                    self.store,
                    self.client,
                    self.monitor,
                    self.cfg,
                    to_time=rec_start,
                )
            except ExtendError as e:
                log.info('Timer %s: Rückwärts-Erweitern nicht möglich (%s)', job.id, e)

            await export_session(session, self.store)
            job.state = 'done'
            self.save()
            self._on_event(job, 'done')
            log.info('Timer %s: fertig (%s)', job.id, session.id)
        except asyncio.CancelledError:
            job.state = 'scheduled'
            self.save()
            raise
        except Exception:
            job.state = 'failed'
            self.save()
            self._on_event(job, 'failed')
            log.exception('Timer %s fehlgeschlagen', job.id)
        finally:
            if self.power is not None:
                self.power.recording_stopped(job.id)
