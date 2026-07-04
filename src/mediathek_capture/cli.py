"""Kommandozeilen-Interface (typer): mcap <befehl>."""

from __future__ import annotations

import asyncio
import getpass
import logging
import re
import shlex
import signal
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Never, Optional

import typer

from .channels import all_channels, get_channel
from .config import load_config
from .epg.cache import EpgCache
from .ffmpeg.concat import build_preview, export_session
from .ffmpeg.cut import keyframe_cut, smart_cut
from .ffmpeg.runner import run_ffmpeg
from .hls.playlist import load_master, load_media, pick_renditions
from .net import ConnectivityMonitor, make_client
from .power.manager import create_power_manager
from .power.wake import probe_wake_command
from .preview.timeshift import TimeshiftUnavailable, build_timeshift
from .probing.prober import Prober
from .probing.schema import SchemaNotRecognized, detect_template
from .recorder.extend import ExtendError, extend_back, extend_forward
from .recorder.live import LiveRecorder
from .recorder.past import record_from_past
from .recorder.session import SessionStore
from .scheduler.ntp import NtpChecker
from .scheduler.timers import TimerManager
from .search.mediathekview import search_vod
from .search.ranking import search_epg
from .storage.paths import cache_dir

app = typer.Typer(help='Videos aus ÖR-Mediatheken/Livestreams aufzeichnen und laden')
timer_app = typer.Typer(help='Timer-Aufnahmen verwalten')
app.add_typer(timer_app, name='timer')
power_app = typer.Typer(help='Energieverwaltung (Suspend verhindern, Aufwachen einrichten)')
app.add_typer(power_app, name='power')

log = logging.getLogger('mcap')


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format='%(asctime)s %(levelname)-7s %(name)s: %(message)s',
        datefmt='%H:%M:%S',
    )
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)


@app.callback()
def _main_callback(verbose: bool = typer.Option(False, '--verbose', '-v')) -> None:
    _setup_logging(verbose)


class Ctx:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.client = make_client(self.cfg.connect_timeout_s, self.cfg.read_timeout_s)
        self.monitor = ConnectivityMonitor(self.client)
        self.store = SessionStore(self.cfg.recordings_path)

    async def close(self) -> None:
        await self.client.aclose()


def run_async(coro_fn: Callable[[Ctx], Awaitable[None]]) -> None:
    """Führt eine async Funktion mit frischem Ctx aus."""

    async def wrapper() -> None:
        ctx = Ctx()
        try:
            return await coro_fn(ctx)
        finally:
            await ctx.close()

    return asyncio.run(wrapper())


def parse_duration(text: str) -> float:
    """ "90", "90s", "30m", "1h30m", "01:30:00" -> Sekunden."""
    text = text.strip().lower()
    if re.fullmatch(r'\d+:\d{2}(:\d{2})?', text):
        parts = [int(p) for p in text.split(':')]
        if len(parts) == 2:
            return parts[0] * 3600 + parts[1] * 60
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    m = re.fullmatch(r'(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?', text)
    if not m or not any(m.groups()):
        raise typer.BadParameter(f'Ungültige Dauer: {text!r}')
    h, mi, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mi * 60 + s


def parse_time(text: str) -> datetime:
    """ "HH:MM" (heute, ggf. gestern wenn in Zukunft), ISO-Datum oder ISO-Zeit."""
    text = text.strip()
    now = datetime.now().astimezone()
    if re.fullmatch(r'\d{1,2}:\d{2}', text):
        hh, mm = (int(p) for p in text.split(':'))
        t = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return t
    return datetime.fromisoformat(text).astimezone()


@app.command()
def channels(group: Optional[str] = typer.Option(None, help='Nach Gruppe filtern')) -> None:
    """Verfügbare Sender auflisten."""
    for ch in all_channels():
        if group and ch.group.lower() != group.lower():
            continue
        live = '' if ch.master_url else '  [kein Livestream]'
        epg = f' epg={ch.epg_provider}' if ch.epg_provider else ''
        typer.echo(f'{ch.id:28s} {ch.name}{epg}{live}')


@app.command()
def info(sender: str) -> None:
    """Verfügbare Qualitäten und Tonspuren eines Senders anzeigen."""

    async def _run(ctx: Ctx) -> None:
        ch = get_channel(sender)
        if not ch.master_url:
            typer.echo(f'{ch.name}: kein Livestream hinterlegt')
            raise typer.Exit(1)
        master = await load_master(ctx.client, ctx.monitor, ch.master_url)
        typer.echo(f'{ch.name}, {ch.master_url}')
        typer.echo('Video:')
        for r in master.videos:
            typer.echo(f'  {r.label}   [{r.kind}]')
        typer.echo('Audio:')
        for r in master.audios:
            typer.echo(f'  {r.label}')
        if not master.audios:
            typer.echo('  (im Videostream enthalten)')

    run_async(_run)


@app.command()
def record(
    sender: str,
    duration: Optional[str] = typer.Option(None, '--duration', '-d', help='z.B. 30m, 1h30m'),
    until: Optional[str] = typer.Option(None, help='Aufnehmen bis Uhrzeit HH:MM'),
    quality: str = typer.Option('best', '--quality', '-q', help='"best" oder z.B. "720p"'),
    audio_lang: Optional[str] = typer.Option(None, help='Tonspur-Sprache, z.B. deu'),
    title: Optional[str] = typer.Option(None, '--title', '-t'),
    export: bool = typer.Option(True, help='Nach der Aufnahme zu MKV zusammenbauen'),
) -> None:
    """Livestream eines Senders aufzeichnen (Strg+C beendet sauber)."""

    async def _run(ctx: Ctx) -> None:
        ch = get_channel(sender)
        if not ch.master_url:
            typer.echo(f'{ch.name}: kein Livestream hinterlegt')
            raise typer.Exit(1)

        master = await load_master(ctx.client, ctx.monitor, ch.master_url)
        try:
            video, audio = pick_renditions(master, quality, audio_lang)
        except RuntimeError as e:
            typer.echo(str(e))
            raise typer.Exit(1) from None
        typer.echo(
            f'Aufnahme: {ch.name}, Video {video.label}' + (f', {audio.label}' if audio else '')
        )

        dur_s = parse_duration(duration) if duration else None
        target_end = parse_time(until) if until else None
        session = ctx.store.create(
            ch,
            title or f'{ch.name} {datetime.now().astimezone():%Y-%m-%d %H:%M}',
            ch.master_url,
            video,
            audio,
            target_end=target_end,
        )
        typer.echo(f'Session: {session.id}')

        recorder = LiveRecorder(
            session,
            ctx.store,
            ctx.client,
            ctx.monitor,
            ctx.cfg,
            on_progress=lambda kind, done, total: print(
                f'\r{kind}: {done}/{total} Segmente ', end='', flush=True
            ),
        )
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, recorder.stop)
        power = create_power_manager(ctx.cfg)
        power.recording_started(session.id)
        try:
            await recorder.run(duration_s=dur_s)
        finally:
            power.recording_stopped(session.id)
            await power.aclose()
        print()
        typer.echo(f'Aufnahme beendet: {session.status}')

        if export:
            out = await export_session(session, ctx.store)
            typer.echo(f'Export: {out}')

    run_async(_run)


@app.command()
def probe(
    sender: str,
    quality: str = typer.Option('best', '--quality', '-q'),
    lookback: str = typer.Option('12h', help='Maximale Rückschau'),
) -> None:
    """Ermitteln, wie weit ein Livestream in die Vergangenheit abrufbar ist."""

    async def _run(ctx: Ctx) -> None:
        ch = get_channel(sender)
        if not ch.master_url:
            typer.echo(f'{ch.name}: kein Livestream hinterlegt')
            raise typer.Exit(1)
        master = await load_master(ctx.client, ctx.monitor, ch.master_url)
        video = master.video_by_quality(quality)
        if video is None:
            typer.echo('Keine Video-Rendition gefunden')
            raise typer.Exit(1)
        media = await load_media(ctx.client, ctx.monitor, video.playlist_url)
        try:
            tpl = detect_template(media)
        except SchemaNotRecognized as e:
            typer.echo(f'Namensschema nicht erkennbar: {e}')
            raise typer.Exit(2) from None

        typer.echo(f'Template: {tpl.template}')
        for f in tpl.fields:
            typer.echo(f'  Feld: {f.kind} (mod={f.modulus}, offset={f.offset}, base={f.base})')
        typer.echo(f'Segmentdauer: {tpl.seg_duration:.2f}s, Zeitanker: {tpl.ref_time}')
        oldest_in_playlist = media.media_sequence
        prober = Prober(
            tpl,
            ctx.client,
            ctx.monitor,
            concurrency=ctx.cfg.probe_concurrency,
            window_k=ctx.cfg.probe_window_k,
            on_progress=lambda msg: typer.echo(f'  {msg}'),
        )
        result = await prober.find_oldest(oldest_in_playlist, parse_duration(lookback))
        typer.echo(
            f'Ältestes verfügbares Segment: n={result.oldest_n}'
            + (f' ({result.oldest_time:%Y-%m-%d %H:%M:%S %Z})' if result.oldest_time else '')
        )
        typer.echo(
            f'Rückschau: {result.lookback_s / 3600:.2f} h über das Playlist-Fenster hinaus'
            f' ({result.stats.requests} Probe-Requests)'
        )

    run_async(_run)


@app.command(name='record-past')
def record_past(
    sender: str,
    from_: str = typer.Option(..., '--from', help='Startzeit (HH:MM oder ISO)'),
    to: str = typer.Option(..., '--to', help='Endzeit (HH:MM oder ISO)'),
    quality: str = typer.Option('best', '--quality', '-q'),
    audio_lang: Optional[str] = typer.Option(None, help='Tonspur-Sprache, z.B. deu'),
    title: Optional[str] = typer.Option(None, '--title', '-t'),
    export: bool = typer.Option(True, help='Nach der Aufnahme zu MKV zusammenbauen'),
) -> None:
    """Bereits gesendetes Material rückwirkend aufzeichnen (per CDN-Probing)."""

    async def _run(ctx: Ctx) -> None:
        ch = get_channel(sender)
        if not ch.master_url:
            typer.echo(f'{ch.name}: kein Livestream hinterlegt')
            raise typer.Exit(1)
        start = parse_time(from_)
        end = parse_time(to)
        master = await load_master(ctx.client, ctx.monitor, ch.master_url)
        try:
            video, audio = pick_renditions(master, quality, audio_lang)
        except RuntimeError as e:
            typer.echo(str(e))
            raise typer.Exit(1) from None
        session = ctx.store.create(
            ch,
            title or f'{ch.name} {start:%Y-%m-%d %H:%M}',
            ch.master_url,
            video,
            audio,
            target_start=start,
            target_end=end,
        )
        typer.echo(f'Session: {session.id}')
        try:
            await record_from_past(
                session,
                ctx.store,
                ctx.client,
                ctx.monitor,
                ctx.cfg,
                on_progress=lambda kind, done, total: print(
                    f'\r{kind}: {done}/{total} Segmente ', end='', flush=True
                ),
            )
        except ExtendError as e:
            typer.echo(f'Fehler: {e}')
            raise typer.Exit(2) from None
        print()
        typer.echo(f'Aufnahme beendet: {session.status}')
        if export:
            out = await export_session(session, ctx.store)
            typer.echo(f'Export: {out}')

    run_async(_run)


@app.command()
def timeshift(
    sender: str,
    quality: str = typer.Option('best', '--quality', '-q'),
    audio_language: Optional[str] = typer.Option(None, '--audio-language', '-a'),
) -> None:
    """Timeshift-Playlist bauen: Seeken in die Vergangenheit ohne Download."""

    async def _run(ctx: Ctx) -> None:
        ch = get_channel(sender)
        if not ch.master_url:
            typer.echo(f'{ch.name}: kein Livestream hinterlegt')
            raise typer.Exit(1)
        out_dir = cache_dir() / 'timeshift' / ch.id
        try:
            source = await build_timeshift(
                ctx.client,
                ctx.monitor,
                ctx.cfg,
                ch,
                out_dir,
                quality=quality,
                audio_language=audio_language,
                on_progress=lambda msg: typer.echo(f'  {msg}'),
            )
        except TimeshiftUnavailable as e:
            typer.echo(f'Timeshift nicht möglich: {e}')
            raise typer.Exit(2) from None
        typer.echo(f'Playlist: {source.playlist_path}')
        typer.echo(
            f'Zeitfenster: {source.start_time:%Y-%m-%d %H:%M:%S %Z} bis '
            f'{source.end_time:%H:%M:%S %Z} ({source.duration_s / 3600:.2f} h)'
        )
        typer.echo(
            'Abspielen z.B.: mpv --demuxer-lavf-o=protocol_whitelist='
            'file,http,https,tcp,tls,crypto,data ' + shlex.quote(str(source.playlist_path))
        )

    run_async(_run)


@app.command()
def extend(
    session_id: str,
    back: Optional[str] = typer.Option(None, help='Vorne anfügen, z.B. 30m'),
    to: Optional[str] = typer.Option(None, help='Vorne anfügen bis Uhrzeit HH:MM'),
    forward: Optional[str] = typer.Option(None, help='Hinten anfügen, z.B. 10m'),
) -> None:
    """Eine Aufnahme vorne (Vergangenheit, per Probing) oder hinten erweitern."""
    if not (back or to or forward):
        raise typer.BadParameter('Eine Richtung angeben: --back/--to/--forward')

    async def _run(ctx: Ctx) -> None:
        session = ctx.store.resolve(session_id)
        if back or to:
            results = await extend_back(
                session,
                ctx.store,
                ctx.client,
                ctx.monitor,
                ctx.cfg,
                seconds=parse_duration(back) if back else None,
                to_time=parse_time(to) if to else None,
            )
            for kind, (added, missing) in results.items():
                typer.echo(f'{kind}: +{added} Segmente vorne ({missing} fehlend)')
        if forward:
            results = await extend_forward(
                session,
                ctx.store,
                ctx.client,
                ctx.monitor,
                ctx.cfg,
                seconds=parse_duration(forward),
            )
            for kind, (added, missing) in results.items():
                typer.echo(f'{kind}: +{added} Segmente hinten ({missing} fehlend)')
        typer.echo("Hinweis: 'mcap export' neu ausführen, um die Datei neu zu bauen.")

    run_async(_run)


@app.command()
def export(
    session_id: str,
    output: Optional[Path] = typer.Option(None, '--output', '-o'),
) -> None:
    """Session aus dem Segment-Cache zu einer MKV-Datei zusammenbauen."""

    async def _run(ctx: Ctx) -> None:
        session = ctx.store.resolve(session_id)
        out = await export_session(
            session,
            ctx.store,
            output,
            on_progress=lambda p: print(f'\rExport: {p * 100:5.1f}% ', end='', flush=True),
        )
        print()
        typer.echo(f'Fertig: {out}')

    run_async(_run)


@app.command()
def cut(
    session_id: str,
    start: str = typer.Option(..., help='In-Punkt, Sekunden oder HH:MM:SS'),
    end: str = typer.Option(..., help='Out-Punkt, Sekunden oder HH:MM:SS'),
    smart: bool = typer.Option(False, help='Framegenau (Ränder re-encodieren)'),
    output: Optional[Path] = typer.Option(None, '--output', '-o'),
) -> None:
    """Aufnahme zuschneiden (Standard: verlustfrei an Keyframes)."""

    async def _run(ctx: Ctx) -> None:
        session = ctx.store.resolve(session_id)
        preview = ctx.store.path(session.id) / 'preview.mkv'
        if not preview.exists():
            typer.echo('Baue preview.mkv ...')
            preview = await build_preview(session, ctx.store)

        def secs(text: str) -> float:
            if ':' in text:
                parts = [float(p) for p in text.split(':')]
                while len(parts) < 3:
                    parts.insert(0, 0.0)
                return parts[0] * 3600 + parts[1] * 60 + parts[2]
            return float(text)

        start_s, end_s = secs(start), secs(end)
        out = output or ctx.store.path(session.id) / 'export' / (
            f'{session.title.replace(" ", "_")}_cut.mkv'
        )
        if smart:
            await smart_cut(preview, out, start_s, end_s)
        else:
            await keyframe_cut(preview, out, start_s, end_s)
        typer.echo(f'Fertig: {out}')

    run_async(_run)


def _epg_db_path() -> Path:
    return cache_dir() / 'epg.sqlite'


@app.command()
def epg(
    sender: str,
    day: str = typer.Option('heute', help='heute | morgen | YYYY-MM-DD'),
    refresh: bool = typer.Option(False, help='Cache umgehen'),
) -> None:
    """Tagesprogramm eines Senders anzeigen."""

    async def _run(ctx: Ctx) -> None:
        ch = get_channel(sender)
        if not ch.epg_provider:
            typer.echo(f'{ch.name}: keine EPG-Quelle hinterlegt')
            raise typer.Exit(1)
        if day == 'heute':
            d = datetime.now().astimezone().date()
        elif day == 'morgen':
            d = datetime.now().astimezone().date() + timedelta(days=1)
        else:
            d = date.fromisoformat(day)

        cache = EpgCache(_epg_db_path(), ctx.cfg.epg_ttl_s)
        try:
            entries = await cache.get_day(ctx.client, ctx.monitor, ch, d, force=refresh)
        finally:
            cache.close()
        if not entries:
            typer.echo('Kein Programm gefunden.')
            return
        now = datetime.now().astimezone()
        for e in entries:
            marker = '▶' if e.start <= now <= e.end else ' '
            sub = f', {e.subtitle}' if e.subtitle else ''
            typer.echo(
                f'{marker} {e.start.astimezone():%H:%M}-{e.end.astimezone():%H:%M}  {e.title}{sub}'
            )

    run_async(_run)


@app.command()
def search(
    text: str,
    days: int = typer.Option(2, help='EPG-Zeitraum: heute + N-1 Folgetage'),
    vod: bool = typer.Option(False, help='Stattdessen Mediatheken (VOD) durchsuchen'),
    limit: int = typer.Option(25, help='Maximale Trefferzahl'),
) -> None:
    """Freitext-Suche über das Programm aller Sender (fuzzy, bestes Match zuerst)."""

    async def _run(ctx: Ctx) -> None:
        if vod:
            results = await search_vod(ctx.client, ctx.monitor, text, size=limit)
            for r in results:
                dur = f' {r.duration_s // 60} min' if r.duration_s else ''
                ts = f'{r.timestamp:%d.%m.%Y %H:%M}' if r.timestamp else '?'
                typer.echo(f'{r.channel:8s} {ts}{dur}  {r.topic}: {r.title}')
                if r.best_url:
                    typer.echo(f'         {r.best_url}')
            if not results:
                typer.echo('Keine Treffer.')
            return

        cache = EpgCache(_epg_db_path(), ctx.cfg.epg_ttl_s)
        try:
            day_list = [datetime.now().astimezone().date() + timedelta(days=i) for i in range(days)]
            typer.echo(f'Lade EPG für {len(day_list)} Tag(e) ...')
            entries = await cache.get_days(ctx.client, ctx.monitor, all_channels(), day_list)
        finally:
            cache.close()
        ranked = search_epg(text, entries, limit=limit)
        by_id = {c.id: c for c in all_channels()}
        for r in ranked:
            e = r.entry
            name = by_id[e.channel_id].name if e.channel_id in by_id else e.channel_id
            typer.echo(
                f'[{r.tier}|{r.score:5.1f}] {name:24s} '
                f'{e.start.astimezone():%a %d.%m. %H:%M}  {e.title}'
            )
        if not ranked:
            typer.echo('Keine Treffer.')

    run_async(_run)


@app.command()
def download(
    url: str,
    output: Optional[Path] = typer.Option(None, '--output', '-o'),
) -> None:
    """Ein Mediathek-Video (m3u8/mp4-URL, z.B. aus 'search --vod') herunterladen."""

    async def _run(ctx: Ctx) -> None:
        out = output or Path(url.split('/')[-1].split('?')[0] or 'video.mkv')
        if out.suffix not in ('.mkv', '.mp4'):
            out = out.with_suffix('.mkv')
        typer.echo(f'Lade {url}\n -> {out}')
        args = ['-i', url, '-c', 'copy', str(out)]
        await run_ffmpeg(
            args,
            on_progress=lambda p: print(f'\r{p * 100:5.1f}% ', end='', flush=True),
        )
        print()
        typer.echo('Fertig.')

    run_async(_run)


@app.command()
def sessions() -> None:
    """Vorhandene Aufnahme-Sessions auflisten."""

    async def _run(ctx: Ctx) -> None:
        for s in ctx.store.list_sessions():
            parts = []
            for kind, _ in s.tracks:
                done, missing, total = ctx.store.coverage(s.id, kind)
                miss = f', {missing} fehlend' if missing else ''
                parts.append(f'{kind}: {done}/{total}{miss}')
            typer.echo(f'{s.id}  [{s.status}]  {" | ".join(parts)}')
        if not ctx.store.list_ids():
            typer.echo('Keine Sessions vorhanden.')

    run_async(_run)


@timer_app.command('add')
def timer_add(
    sender: str,
    start: str = typer.Option(..., help='Beginn, z.B. "2026-07-04 20:15" oder "20:15"'),
    end: str = typer.Option(..., help='Ende der Sendung'),
    title: Optional[str] = typer.Option(None, '--title', '-t'),
    pre: Optional[str] = typer.Option(None, help='Vorlaufpuffer (Default aus Config)'),
    post: Optional[str] = typer.Option(None, help='Nachlaufpuffer (Default aus Config)'),
    quality: str = typer.Option('best', '--quality', '-q'),
    audio_lang: Optional[str] = typer.Option(None),
) -> None:
    """Timer-Aufnahme anlegen (Zeiten manuell)."""

    async def _run(ctx: Ctx) -> None:
        ch = get_channel(sender)
        mgr = TimerManager(ctx.cfg, ctx.store, ctx.client, ctx.monitor)
        start_dt, end_dt = parse_time(start), parse_time(end)
        job = mgr.add(
            ch.id,
            title or f'{ch.name} {start_dt:%Y-%m-%d %H:%M}',
            start_dt,
            end_dt,
            pre_pad_s=int(parse_duration(pre)) if pre else None,
            post_pad_s=int(parse_duration(post)) if post else None,
            quality=quality,
            audio_language=audio_lang,
        )
        typer.echo(f'Timer {job.id}: {job.title} {job.start:%d.%m. %H:%M}-{job.end:%H:%M}')
        typer.echo("Der Timer wird von 'mcap daemon' (oder der GUI) ausgeführt.")

    run_async(_run)


@timer_app.command('add-epg')
def timer_add_epg(
    text: str,
    days: int = typer.Option(3, help='Suchzeitraum in Tagen'),
    quality: str = typer.Option('best', '--quality', '-q'),
) -> None:
    """Timer aus der EPG-Suche anlegen (nächste künftige Sendung, bester Treffer)."""

    async def _run(ctx: Ctx) -> None:
        cache = EpgCache(_epg_db_path(), ctx.cfg.epg_ttl_s)
        try:
            day_list = [datetime.now().astimezone().date() + timedelta(days=i) for i in range(days)]
            entries = await cache.get_days(ctx.client, ctx.monitor, all_channels(), day_list)
        finally:
            cache.close()
        now = datetime.now().astimezone()
        future = [e for e in entries if e.start > now]
        ranked = search_epg(text, future, limit=1)
        if not ranked:
            typer.echo('Keine künftige Sendung gefunden.')
            raise typer.Exit(1)
        e = ranked[0].entry
        mgr = TimerManager(ctx.cfg, ctx.store, ctx.client, ctx.monitor)
        job = mgr.add(
            e.channel_id,
            e.title,
            e.start,
            e.end,
            quality=quality,
            epg_ref={'title': e.title, 'provider': e.provider},
        )
        typer.echo(
            f'Timer {job.id}: {job.title} auf {e.channel_id} '
            f'{job.start:%a %d.%m. %H:%M}-{job.end:%H:%M} '
            f'(Puffer -{job.pre_pad_s // 60}/+{job.post_pad_s // 60} min)'
        )

    run_async(_run)


@timer_app.command('list')
def timer_list() -> None:
    """Alle Timer anzeigen."""

    async def _run(ctx: Ctx) -> None:
        mgr = TimerManager(ctx.cfg, ctx.store, ctx.client, ctx.monitor)
        for j in mgr.list_jobs():
            typer.echo(
                f'{j.id}  [{j.state:9s}] {j.channel_id:14s} '
                f'{j.start:%a %d.%m. %H:%M}-{j.end:%H:%M}  {j.title}'
            )
        if not mgr.jobs:
            typer.echo('Keine Timer.')

    run_async(_run)


@timer_app.command('rm')
def timer_rm(job_id: str) -> None:
    """Timer löschen."""

    async def _run(ctx: Ctx) -> None:
        mgr = TimerManager(ctx.cfg, ctx.store, ctx.client, ctx.monitor)
        mgr.remove(job_id)
        typer.echo('Gelöscht.')

    run_async(_run)


@power_app.command('status')
def power_status() -> None:
    """Energiestatus anzeigen (Modus, Backends, Aufwach-Fähigkeit)."""

    async def _run(ctx: Ctx) -> None:
        power = create_power_manager(ctx.cfg)
        st = power.status()
        wake_ok = await probe_wake_command(ctx.cfg.power_wake_command)
        typer.echo(f'Modus: {st.mode}')
        typer.echo(
            f'XFCE-Kompatibilität (Session-PM-Inhibit): {"aktiv" if st.xfce_compat else "aus"}'
        )
        typer.echo(
            f'Deckel-zu zusätzlich blockieren: {"ja" if ctx.cfg.power_inhibit_lid else "nein"}'
        )
        typer.echo(
            f'Aufwachen per RTC-Alarm möglich: {"ja" if wake_ok else "nein (siehe mcap power setup)"}'
        )
        typer.echo('Locks werden vom laufenden Daemon bzw. der GUI gehalten.')

    run_async(_run)


@power_app.command('setup')
def power_setup() -> None:
    """Aufwachen per RTC-Alarm einrichten (sudoers-Anleitung + Prüfung)."""

    async def _run(ctx: Ctx) -> None:
        binary = next(
            (t for t in shlex.split(ctx.cfg.power_wake_command) if t not in ('sudo', '-n')),
            '/usr/sbin/rtcwake',
        )
        user = getpass.getuser()
        typer.echo('Damit das System vor einem Timer aufwachen kann, braucht')
        typer.echo(f'{binary} sudo ohne Passwort. Einmalige Einrichtung:')
        typer.echo('')
        typer.echo(f'  echo "{user} ALL=(root) NOPASSWD: {binary}" | \\')
        typer.echo('    sudo tee /etc/sudoers.d/mediathek-capture')
        typer.echo('  sudo chmod 440 /etc/sudoers.d/mediathek-capture')
        typer.echo('')
        typer.echo('Danach in der Config power_mode = "sleep_wake" setzen.')
        ok = await probe_wake_command(ctx.cfg.power_wake_command)
        typer.echo(f'Aktueller Stand, Aufwachen möglich: {"ja" if ok else "nein"}')

    run_async(_run)


@app.command()
def daemon() -> None:
    """Timer-Daemon: wartet auf fällige Timer und zeichnet auf (Strg+C beendet)."""

    async def _run(ctx: Ctx) -> None:
        power = create_power_manager(ctx.cfg)
        mgr = TimerManager(ctx.cfg, ctx.store, ctx.client, ctx.monitor, power=power)
        power.on_resume.append(mgr.on_system_resume)
        await power.start()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        pending = [j for j in mgr.list_jobs() if j.state == 'scheduled']
        typer.echo(f'Timer-Daemon läuft, {len(pending)} Timer eingeplant.')
        typer.echo(f'Energie: {power.summary()}')
        try:
            await mgr.run(stop)
        finally:
            await power.aclose()

    run_async(_run)


@app.command()
def gui() -> Never:
    """Grafische Oberfläche starten."""
    from .gui.app import run_gui

    raise typer.Exit(run_gui())


@app.command()
def ntp() -> None:
    """Systemzeit gegen NTP prüfen."""

    async def _run(ctx: Ctx) -> None:
        checker = NtpChecker(ctx.cfg.ntp_server)
        status = await checker.check()
        if status.offset_s is None:
            typer.echo(f'NTP-Prüfung fehlgeschlagen: {status.error}')
            raise typer.Exit(1)
        typer.echo(f'Offset zu {ctx.cfg.ntp_server}: {status.offset_s:+.3f} s')
        if status.is_warning(ctx.cfg.ntp_warn_offset_s):
            typer.echo('WARNUNG: Systemuhr weicht deutlich ab!')

    run_async(_run)


def main() -> None:
    app()


if __name__ == '__main__':
    main()
