"""Tests der GUI-Views (Senderliste, EPG, Suche, Aufnahmen, Timer).

run_bg wird synchron ausgeführt (asyncio.run), damit die Slots deterministisch
testbar sind; Netzwerk kommt aus dem Fake-CDN der gui_services-Fixture.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import ClassVar

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QMessageBox

from mediathek_capture.channels import get_channel
from mediathek_capture.gui.views import channels_view as cv_mod
from mediathek_capture.gui.views import epg_view as epg_mod
from mediathek_capture.gui.views import recordings_view as rec_mod
from mediathek_capture.gui.views import search_view as search_mod
from mediathek_capture.gui.views import timers_view as timers_mod
from mediathek_capture.gui.views.channels_view import ChannelsView
from mediathek_capture.gui.views.epg_view import EpgView
from mediathek_capture.gui.views.recordings_view import RecordingsView
from mediathek_capture.gui.views.search_view import SearchView
from mediathek_capture.gui.views.timers_view import TimerDialog, TimersView
from mediathek_capture.models import EpgEntry
from mediathek_capture.search.mediathekview import VodResult
from tests.conftest import zdf_channel

T0 = datetime(2026, 7, 3, 12, 0, tzinfo=timezone.utc)


def sync_run_bg(coro, error_cb=None):
    """run_bg-Ersatz: führt die Coroutine sofort und synchron aus."""

    async def wrapper():
        try:
            return await coro
        except Exception as e:
            if error_cb:
                error_cb(str(e))

    return asyncio.run(wrapper())


@pytest.fixture(autouse=True)
def patch_run_bg(monkeypatch):
    for mod in (cv_mod, epg_mod, rec_mod, search_mod, timers_mod):
        if hasattr(mod, 'run_bg'):
            monkeypatch.setattr(mod, 'run_bg', sync_run_bg)


def epg_entry(title='Tagesschau', channel_id='zdf', start=None, minutes=15) -> EpgEntry:
    start = start or (datetime.now().astimezone() + timedelta(hours=1))
    return EpgEntry(
        provider='zdf',
        channel_id=channel_id,
        title=title,
        start=start,
        end=start + timedelta(minutes=minutes),
        subtitle='Sub',
    )


class FakeEpgCache:
    entries: ClassVar[list[EpgEntry]] = []
    fail = False

    async def get_day(self, client, monitor, channel, day, force=False):
        if FakeEpgCache.fail:
            raise RuntimeError('EPG kaputt')
        return list(self.entries)

    async def get_days(self, client, monitor, channels, days):
        return list(self.entries)

    def close(self):
        pass


@pytest.fixture
def epg_services(gui_services, monkeypatch):
    FakeEpgCache.entries = [epg_entry()]
    FakeEpgCache.fail = False
    monkeypatch.setattr(gui_services, 'epg_cache', FakeEpgCache())
    return gui_services


def select_channel(view: ChannelsView, channel_id: str) -> None:
    for i in range(view.list.count()):
        item = view.list.item(i)
        ch = item.data(Qt.ItemDataRole.UserRole)
        if ch is not None and ch.id == channel_id:
            view.list.setCurrentItem(item)
            return
    raise AssertionError(f'Sender {channel_id} nicht in der Liste')


class TestChannelsView:
    def test_filter_escape_unfocuses(self, qtbot):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QKeyEvent

        view = ChannelsView()
        qtbot.addWidget(view)
        escapes = []
        view.filter_edit.escape_pressed.connect(lambda: escapes.append(True))
        esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        view.filter_edit.keyPressEvent(esc)
        assert escapes == [True]
        # normale Taste geht weiter an das QLineEdit
        a = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, 'a')
        view.filter_edit.keyPressEvent(a)
        assert view.filter_edit.text() == 'a'

    def test_populate_and_filter(self, qtbot):
        view = ChannelsView()
        qtbot.addWidget(view)
        assert view.list.count() > 45  # Sender + Gruppenköpfe
        view.filter_edit.setText('zdf')
        visible = [
            view.list.item(i) for i in range(view.list.count()) if not view.list.item(i).isHidden()
        ]
        assert all('ZDF' in item.text().upper() for item in visible)
        view.filter_edit.setText('')
        assert not view.list.item(0).isHidden()  # Gruppenkopf wieder sichtbar

    def test_selection_signals(self, qtbot):
        view = ChannelsView()
        qtbot.addWidget(view)
        selected, previews = [], []
        view.channel_selected.connect(selected.append)
        view.preview_requested.connect(previews.append)

        select_channel(view, 'zdf')
        assert selected[-1].id == 'zdf'

        view._emit_preview()
        assert previews[-1].id == 'zdf'
        view._on_double_click(view.list.currentItem())
        assert len(previews) == 2

    def test_live_button_toggles_text(self, qtbot):
        view = ChannelsView()
        qtbot.addWidget(view)
        assert view.live_btn.text() == '\u25b6 Livestream'
        view.set_live_running(True)
        assert 'stoppen' in view.live_btn.text()
        view.set_live_running(False)
        assert view.live_btn.text() == '\u25b6 Livestream'

    def test_no_stream_channels_do_not_emit(self, qtbot):
        view = ChannelsView()
        qtbot.addWidget(view)
        previews = []
        view.preview_requested.connect(previews.append)
        select_channel(view, 'srf1')  # kein Livestream
        view._emit_preview()
        view._on_double_click(view.list.currentItem())
        assert previews == []

    def test_actions_without_selection(self, qtbot):
        view = ChannelsView()
        qtbot.addWidget(view)
        assert view.selected_channel() is None
        view._emit_preview()


class TestEpgView:
    def test_load_and_render(self, qtbot, epg_services):
        FakeEpgCache.entries = [
            epg_entry('Künftig'),
            epg_entry('Läuft', start=datetime.now().astimezone() - timedelta(minutes=5)),
        ]
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view.set_channel(zdf_channel())
        assert view.table.rowCount() == 2
        assert '2 Sendungen' in view.status.text()
        running_item = view.table.item(1, 2)
        assert running_item is not None
        running_font = running_item.font()
        assert running_font.bold()  # laufende Sendung fett

    def test_channel_without_provider(self, qtbot, epg_services):
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view.set_channel(get_channel('dw'))
        assert 'keine EPG-Quelle' in view.status.text()

    def test_reload_without_channel(self, qtbot, epg_services):
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view.reload()  # kein Sender gewählt -> no-op

    def test_error_shows_message(self, qtbot, epg_services):
        FakeEpgCache.fail = True
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view.set_channel(zdf_channel())
        assert 'kaputt' in view.status.text()

    def test_stale_response_is_dropped(self, qtbot, epg_services):
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view.channel = zdf_channel()
        # Antwort für einen anderen Sender/Tag verwerfen
        sync_run_bg(view._load(get_channel('ard'), view.day_box.currentData(), False))
        assert view.table.rowCount() == 0

    def test_record_future_creates_timer(self, qtbot, epg_services):
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        created = []
        view.timer_created.connect(lambda: created.append(True))
        view.set_channel(zdf_channel())
        view.table.selectRow(0)
        view._record_selected()
        assert created
        assert 'Timer' in view.status.text()
        assert len(epg_services.timer_manager.jobs) == 1

    def test_record_running_starts_now(self, qtbot, epg_services):
        FakeEpgCache.entries = [
            epg_entry('Läuft', start=datetime.now().astimezone() - timedelta(minutes=5))
        ]
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view.set_channel(zdf_channel())
        view.table.selectRow(0)
        view._record_selected()
        assert 'läuft an' in view.status.text()

    def test_record_without_selection_or_stream(self, qtbot, epg_services):
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view._record_selected()  # keine Auswahl -> no-op

    def test_record_channel_without_stream(self, qtbot, epg_services):
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        srf = get_channel('srf1')
        FakeEpgCache.entries = [epg_entry(channel_id='srf1')]
        view.set_channel(srf)
        assert view.status.text()  # EPG geladen
        view.table.selectRow(0)
        view._record_selected()
        assert 'keinen aufnehmbaren Livestream' in view.status.text()

    def test_record_with_vanished_item(self, qtbot, epg_services, monkeypatch):
        view = EpgView(epg_services)
        qtbot.addWidget(view)
        view.set_channel(zdf_channel())
        view.table.selectRow(0)
        monkeypatch.setattr(view.table, 'item', lambda r, c: None)
        view._record_selected()  # Zeile existiert nicht mehr -> no-op
        assert not epg_services.timer_manager.jobs


class TestSearchView:
    def test_epg_search_and_timer(self, qtbot, epg_services):
        FakeEpgCache.entries = [epg_entry('Sportschau')]
        view = SearchView(epg_services)
        qtbot.addWidget(view)
        created = []
        view.timer_created.connect(lambda: created.append(True))

        view.edit.setText('sportschau')
        view._search_now()
        assert view.table.rowCount() == 1
        view.table.selectRow(0)
        view._do_action()
        assert created and len(epg_services.timer_manager.jobs) == 1

    def test_short_query_is_ignored(self, qtbot, epg_services):
        view = SearchView(epg_services)
        qtbot.addWidget(view)
        view.edit.setText('x')
        view._search_now()
        assert view.table.rowCount() == 0

    def test_stale_epg_response_dropped(self, qtbot, epg_services):
        FakeEpgCache.entries = [epg_entry('Sportschau')]
        view = SearchView(epg_services)
        qtbot.addWidget(view)
        view.edit.setText('geändert')
        sync_run_bg(view._search_epg('sportschau'))
        assert view.table.rowCount() == 0

    def test_timer_for_channel_without_stream(self, qtbot, epg_services):
        FakeEpgCache.entries = [epg_entry('SRF Ding', channel_id='srf1')]
        view = SearchView(epg_services)
        qtbot.addWidget(view)
        view.edit.setText('srf ding')
        view._search_now()
        view.table.selectRow(0)
        view._do_action()
        assert 'keinen aufnehmbaren Livestream' in view.status.text()

    def test_action_without_selection(self, qtbot, epg_services):
        view = SearchView(epg_services)
        qtbot.addWidget(view)
        view._do_action()  # no-op

    @pytest.fixture
    def vod_view(self, qtbot, epg_services, monkeypatch):
        async def fake_vod(client, monitor, query, size=60):
            return [
                VodResult(
                    channel='WDR',
                    topic='Rock',
                    title='Konzert',
                    timestamp=T0,
                    duration_s=3600,
                    url_video='https://v/x.mp4',
                ),
                VodResult(
                    channel='ARD', topic='', title='Ohne URL', timestamp=None, duration_s=None
                ),
            ]

        monkeypatch.setattr(search_mod, 'search_vod', fake_vod)
        view = SearchView(epg_services)
        qtbot.addWidget(view)
        view.vod_radio.setChecked(True)
        assert view.action_btn.text() == 'Herunterladen'
        view.edit.setText('konzert')
        view._search_now()
        return view

    def test_vod_search_and_download(self, vod_view, tmp_path, monkeypatch):
        view = vod_view
        assert view.table.rowCount() == 2

        target = tmp_path / 'ziel.mkv'
        monkeypatch.setattr(
            search_mod.QFileDialog,
            'getSaveFileName',
            staticmethod(lambda *a, **kw: (str(target), '')),
        )
        ffmpeg_calls = []
        seen_values, progress_events, activities = [], [], []
        view.download_progress.connect(progress_events.append)
        view.activity.connect(activities.append)

        async def fake_ffmpeg(args, on_progress=None, duration_hint_s=None):
            ffmpeg_calls.append(args)
            assert on_progress is not None
            assert duration_hint_s == 3600  # aus VodResult.duration_s
            on_progress(0.5)
            seen_values.append(view.progress.value())

        monkeypatch.setattr(search_mod, 'run_ffmpeg', fake_ffmpeg)
        view.table.selectRow(0)
        view._do_action()
        assert ffmpeg_calls and 'Fertig' in view.status.text()
        assert seen_values == [50]  # Balken zeigte 50 %
        assert not view.progress.isVisibleTo(view)  # nach Abschluss ausgeblendet
        # Statusleisten-Signale: Start (0), 50 %, dann ausblenden
        assert progress_events == [0, 50, view.PROGRESS_DONE]
        assert any('Download Konzert: 50 %' in a for a in activities)
        assert any(a.startswith('Fertig:') for a in activities)

    def test_vod_download_without_duration_uses_busy_bar(self, vod_view, tmp_path, monkeypatch):
        view = vod_view
        view._results[0] = view._results[0].__class__(
            channel='WDR',
            topic='',
            title='Unbekannt',
            timestamp=None,
            duration_s=None,
            url_video='https://v/x.mp4',
        )
        target = tmp_path / 'busy.mkv'
        monkeypatch.setattr(
            search_mod.QFileDialog,
            'getSaveFileName',
            staticmethod(lambda *a, **kw: (str(target), '')),
        )
        progress_events, ranges = [], []
        view.download_progress.connect(progress_events.append)

        async def fake_ffmpeg(args, on_progress=None, duration_hint_s=None):
            assert duration_hint_s is None  # keine Dauer -> kein Prozent-Hint
            ranges.append((view.progress.minimum(), view.progress.maximum()))
            assert on_progress is not None
            on_progress(1.0)  # run_ffmpeg meldet am Ende immer 1.0

        monkeypatch.setattr(search_mod, 'run_ffmpeg', fake_ffmpeg)
        view.table.selectRow(0)
        view._do_action()
        assert ranges == [(0, 0)]  # unbestimmter Laufbalken
        assert progress_events == [view.PROGRESS_BUSY, 100, view.PROGRESS_DONE]

    def test_vod_download_failure_resets_progress(self, vod_view, tmp_path, monkeypatch):
        view = vod_view
        target = tmp_path / 'kaputt.mkv'
        monkeypatch.setattr(
            search_mod.QFileDialog,
            'getSaveFileName',
            staticmethod(lambda *a, **kw: (str(target), '')),
        )
        progress_events = []
        view.download_progress.connect(progress_events.append)

        async def boom(args, on_progress=None, duration_hint_s=None):
            raise RuntimeError('Netz weg')

        monkeypatch.setattr(search_mod, 'run_ffmpeg', boom)
        view.table.selectRow(0)
        view._do_action()
        assert 'fehlgeschlagen' in view.status.text()
        assert not view.progress.isVisibleTo(view)
        assert progress_events[-1] == view.PROGRESS_DONE

    def test_vod_download_cancelled(self, vod_view, monkeypatch):
        view = vod_view
        monkeypatch.setattr(
            search_mod.QFileDialog, 'getSaveFileName', staticmethod(lambda *a, **kw: ('', ''))
        )
        view.table.selectRow(0)
        view._do_action()  # Abbruch im Dialog

    def test_vod_without_url(self, vod_view):
        view = vod_view
        view.table.selectRow(1)
        view._do_action()
        assert 'Kein Video-Link' in view.status.text()

    def test_stale_vod_response_dropped(self, vod_view):
        view = vod_view
        view.edit.setText('was anderes')
        sync_run_bg(view._search_vod('konzert'))


class TestRecordingsView:
    @pytest.fixture
    def view_with_session(self, qtbot, gui_services):
        from tests.test_session_store import make_session

        session = make_session(gui_services.store, zdf_channel(), title='Aufnahme1')
        view = RecordingsView(gui_services)
        qtbot.addWidget(view)
        view.refresh()
        view.table.selectRow(0)
        return view, session

    def test_refresh_lists_sessions(self, view_with_session, gui_services):
        view, session = view_with_session
        assert view.table.rowCount() == 1
        assert view.selected_id() == session.id
        # aktive Aufnahme wird markiert
        gui_services._recorders[session.id] = object()
        view.refresh()
        assert '● recording' in view.table.item(0, 1).text()
        del gui_services._recorders[session.id]

    def test_play_builds_preview(self, view_with_session, monkeypatch):
        view, _session = view_with_session
        played = []
        view.play_requested.connect(played.append)

        async def fake_preview(s, store):
            return store.path(s.id) / 'preview.mkv'

        monkeypatch.setattr(rec_mod, 'build_preview', fake_preview)
        view._play()
        assert played and played[0].endswith('preview.mkv')

    def test_stop_and_cut_signals(self, view_with_session, gui_services):
        view, session = view_with_session
        stopped = []
        gui_services.stop_recording = lambda sid: stopped.append(sid)
        view._stop()
        assert stopped == [session.id]
        cut = []
        view.cut_requested.connect(cut.append)
        view._cut()
        assert cut == [session.id]

    def test_extend_back_flow(self, view_with_session, monkeypatch):
        view, _session = view_with_session
        monkeypatch.setattr(
            rec_mod.QInputDialog, 'getInt', staticmethod(lambda *a, **kw: (15, True))
        )
        calls = {}

        async def fake_back(s, *a, seconds=None, **kw):
            calls['seconds'] = seconds
            return {'video': (5, 1)}

        monkeypatch.setattr(rec_mod, 'extend_back', fake_back)
        view._extend_back()
        assert calls['seconds'] == 900
        assert '+5 Segmente' in view.status.text()

    def test_extend_forward_flow(self, view_with_session, monkeypatch):
        view, _session = view_with_session
        monkeypatch.setattr(
            rec_mod.QInputDialog, 'getInt', staticmethod(lambda *a, **kw: (10, True))
        )

        async def fake_forward(s, *a, seconds=None, **kw):
            return {'video': (2, 0)}

        monkeypatch.setattr(rec_mod, 'extend_forward', fake_forward)
        view._extend_forward()
        assert '+2 Segmente' in view.status.text()

    def test_extend_cancelled_dialog(self, view_with_session, monkeypatch):
        view, _ = view_with_session
        monkeypatch.setattr(
            rec_mod.QInputDialog, 'getInt', staticmethod(lambda *a, **kw: (0, False))
        )
        view._extend_back()
        view._extend_forward()

    def test_extend_error_shown(self, view_with_session, monkeypatch):
        from mediathek_capture.recorder.extend import ExtendError

        view, _ = view_with_session
        monkeypatch.setattr(
            rec_mod.QInputDialog, 'getInt', staticmethod(lambda *a, **kw: (5, True))
        )

        async def boom(*a, **kw):
            raise ExtendError('kein Namensschema')

        monkeypatch.setattr(rec_mod, 'extend_back', boom)
        view._extend_back()
        assert 'kein Namensschema' in view.status.text()

    def test_export_flow(self, view_with_session, monkeypatch):
        view, _session = view_with_session

        async def fake_export(s, store, on_progress=None):
            assert on_progress is not None
            on_progress(1.0)
            return store.path(s.id) / 'export' / 'out.mkv'

        monkeypatch.setattr(rec_mod, 'export_session', fake_export)
        view._export()
        assert 'Export fertig' in view.status.text()

    def test_delete_flow(self, view_with_session, gui_services, monkeypatch):
        view, session = view_with_session
        monkeypatch.setattr(
            rec_mod.QMessageBox,
            'question',
            staticmethod(lambda *a, **kw: QMessageBox.StandardButton.Yes),
        )
        view._delete()
        assert view.table.rowCount() == 0
        assert not gui_services.store.path(session.id).exists()

    def test_delete_declined_and_recording_guard(
        self, view_with_session, gui_services, monkeypatch
    ):
        view, session = view_with_session
        gui_services._recorders[session.id] = object()
        view._delete()
        assert 'Erst die Aufnahme stoppen' in view.status.text()
        del gui_services._recorders[session.id]
        monkeypatch.setattr(
            rec_mod.QMessageBox,
            'question',
            staticmethod(lambda *a, **kw: QMessageBox.StandardButton.No),
        )
        view._delete()
        assert gui_services.store.path(session.id).exists()

    def test_actions_without_selection(self, qtbot, gui_services):
        view = RecordingsView(gui_services)
        qtbot.addWidget(view)
        for action in (
            view._play,
            view._stop,
            view._extend_back,
            view._extend_forward,
            view._export,
            view._cut,
            view._delete,
        ):
            action()  # alle no-ops ohne Auswahl


class TestTimersView:
    def test_refresh_and_delete(self, qtbot, gui_services):
        mgr = gui_services.timer_manager
        start = datetime.now().astimezone() + timedelta(hours=1)
        job = mgr.add('zdf', 'Sichtbar', start, start + timedelta(minutes=30))
        view = TimersView(gui_services)
        qtbot.addWidget(view)
        assert view.table.rowCount() == 1
        title_item = view.table.item(0, 4)
        assert title_item is not None and 'Sichtbar' in title_item.text()

        view.table.selectRow(0)
        view._delete()
        assert job.id not in mgr.jobs
        view._delete()  # nichts mehr ausgewählt -> no-op

    def test_delete_unknown_job_shows_error(self, qtbot, gui_services):
        mgr = gui_services.timer_manager
        start = datetime.now().astimezone() + timedelta(hours=1)
        job = mgr.add('zdf', 'Weg', start, start + timedelta(minutes=30))
        view = TimersView(gui_services)
        qtbot.addWidget(view)
        view.table.selectRow(0)
        mgr.remove(job.id)  # hinter dem Rücken der View
        view._delete()
        assert view.status.text()

    def test_dialog_creates_timer(self, qtbot, gui_services):
        dialog = TimerDialog(gui_services)
        qtbot.addWidget(dialog)
        dialog.title_edit.setText('Dialog-Timer')
        dialog.create_timer()
        jobs = list(gui_services.timer_manager.jobs.values())
        assert jobs and jobs[0].title == 'Dialog-Timer'

    def test_dialog_default_title(self, qtbot, gui_services):
        dialog = TimerDialog(gui_services)
        qtbot.addWidget(dialog)
        dialog.create_timer()
        jobs = list(gui_services.timer_manager.jobs.values())
        assert jobs[0].title  # generierter Titel

    def test_add_button_accepted_and_rejected(self, qtbot, gui_services, monkeypatch):
        view = TimersView(gui_services)
        qtbot.addWidget(view)
        monkeypatch.setattr(TimerDialog, 'exec', lambda self: QDialog.DialogCode.Accepted)
        view._add()
        assert len(gui_services.timer_manager.jobs) == 1
        monkeypatch.setattr(TimerDialog, 'exec', lambda self: QDialog.DialogCode.Rejected)
        view._add()
        assert len(gui_services.timer_manager.jobs) == 1


class TestViewGaps:
    def test_selection_callback_with_none(self, qtbot):
        view = ChannelsView()
        qtbot.addWidget(view)
        view._on_selection(None, None)  # Auswahl aufgehoben -> kein Signal

    def test_reselect_skips_other_rows(self, qtbot, gui_services):
        from tests.test_session_store import make_session

        first = make_session(gui_services.store, zdf_channel(), title='Erste')
        make_session(gui_services.store, zdf_channel(), title='Zweite')
        view = RecordingsView(gui_services)
        qtbot.addWidget(view)
        # neueste zuerst: 'Erste' liegt in Zeile 1 -> _reselect muss über
        # die nicht passende Zeile 0 hinweg iterieren
        for row in range(view.table.rowCount()):
            row_item = view.table.item(row, 0)
            if row_item is not None and row_item.data(Qt.ItemDataRole.UserRole) == first.id:
                view.table.selectRow(row)
        view.refresh()
        assert view.selected_id() == first.id
