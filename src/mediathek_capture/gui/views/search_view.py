"""Suche: Freitext über das EPG aller Sender (fuzzy) oder VOD (MediathekViewWeb)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...channels import all_channels
from ...ffmpeg.runner import run_ffmpeg
from ...models import EpgEntry
from ...search.mediathekview import VodResult, search_vod
from ...search.ranking import search_epg
from ..services import AppServices, run_bg

DEBOUNCE_MS = 400


class SearchView(QWidget):
    timer_created = Signal()
    # Download-Fortschritt für die Statusleiste: 0..100 = Prozent,
    # BUSY (-2) = Dauer unbekannt (Laufbalken), DONE (-1) = ausblenden
    download_progress = Signal(int)
    activity = Signal(str)  # Meldung für die Statusleiste

    PROGRESS_DONE = -1
    PROGRESS_BUSY = -2

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self._results: list = []

        self.edit = QLineEdit()
        self.edit.setPlaceholderText('Sendung suchen (fuzzy, bester Treffer zuerst) ...')
        self.edit.setToolTip(
            'Freitextsuche über das Programm aller Sender und die Mediatheken\n'
            '(ab 2 Zeichen, sucht automatisch)'
        )
        self.epg_radio = QRadioButton('Programm (EPG)')
        self.epg_radio.setChecked(True)
        self.vod_radio = QRadioButton('Mediatheken (VOD)')
        for radio in (self.epg_radio, self.vod_radio):
            radio.toggled.connect(lambda _: self._trigger())

        top = QHBoxLayout()
        top.addWidget(self.edit, 1)
        top.addWidget(self.epg_radio)
        top.addWidget(self.vod_radio)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['Sender', 'Zeit', 'Titel', 'Details'])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        self.action_btn = QPushButton('Timer anlegen')
        self.action_btn.setToolTip(
            'EPG-Treffer: Timer mit Sendung/Sender/Zeiten anlegen;\n'
            'Mediatheken-Treffer: Video herunterladen'
        )
        self.action_btn.clicked.connect(self._do_action)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFixedWidth(220)
        self.progress.setToolTip('Fortschritt des Mediathek-Downloads')
        self.progress.hide()
        self.status = QLabel('')
        bottom = QHBoxLayout()
        bottom.addWidget(self.action_btn)
        bottom.addWidget(self.progress)
        bottom.addWidget(self.status, 1)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(DEBOUNCE_MS)
        self._debounce.timeout.connect(self._search_now)
        self.edit.textChanged.connect(lambda _: self._debounce.start())
        self.edit.returnPressed.connect(self._search_now)

    def _trigger(self) -> None:
        self.action_btn.setText('Timer anlegen' if self.epg_radio.isChecked() else 'Herunterladen')
        self._debounce.start()

    def _search_now(self) -> None:
        query = self.edit.text().strip()
        if len(query) < 2:
            return
        self.status.setText('Suche ...')
        if self.epg_radio.isChecked():
            run_bg(self._search_epg(query), self.status.setText)
        else:
            run_bg(self._search_vod(query), self.status.setText)

    async def _search_epg(self, query: str) -> None:
        days = [datetime.now().astimezone().date() + timedelta(days=i) for i in range(3)]
        entries = await self.services.epg_cache.get_days(
            self.services.client, self.services.monitor, all_channels(), days
        )
        if query != self.edit.text().strip():
            return
        ranked = search_epg(query, entries, limit=100)
        by_id = {c.id: c for c in all_channels()}
        self._results = [r.entry for r in ranked]
        self.table.setRowCount(len(ranked))
        for row, r in enumerate(ranked):
            e = r.entry
            name = by_id[e.channel_id].name if e.channel_id in by_id else e.channel_id
            cells = [
                name,
                f'{e.start.astimezone():%a %d.%m. %H:%M}',
                e.title,
                e.subtitle or '',
            ]
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
        self.status.setText(f'{len(ranked)} Treffer im Programm')

    async def _search_vod(self, query: str) -> None:
        results = await search_vod(self.services.client, self.services.monitor, query, size=60)
        if query != self.edit.text().strip():
            return
        self._results = results
        self.table.setRowCount(len(results))
        for row, r in enumerate(results):
            dur = f'{r.duration_s // 60} min' if r.duration_s else ''
            cells = [
                r.channel,
                f'{r.timestamp:%d.%m.%Y %H:%M}' if r.timestamp else '?',
                f'{r.topic}: {r.title}' if r.topic else r.title,
                dur,
            ]
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
        self.status.setText(f'{len(results)} Mediathek-Treffer')

    def _do_action(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._results):
            return
        result = self._results[row]
        if self.epg_radio.isChecked():
            self._create_timer(result)
        else:
            self._download_vod(result)

    def _create_timer(self, entry: EpgEntry) -> None:
        by_id = {c.id: c for c in all_channels()}
        channel = by_id.get(entry.channel_id)
        if channel is None or not channel.master_url:
            self.status.setText('Sender hat keinen aufnehmbaren Livestream.')
            return
        job = self.services.timer_manager.add(
            entry.channel_id,
            entry.title,
            entry.start,
            entry.end,
            epg_ref={'title': entry.title, 'provider': entry.provider},
        )
        verb = 'Aufnahme startet' if entry.start <= datetime.now().astimezone() else 'Timer'
        self.status.setText(f'{verb} {job.id}: {entry.title}')
        self.timer_created.emit()

    def _download_vod(self, result: VodResult) -> None:
        url = result.best_url
        if not url:
            self.status.setText('Kein Video-Link vorhanden.')
            return
        safe = result.title.replace('/', '-').replace(' ', '_')[:80]
        default = str(self.services.cfg.recordings_path / 'downloads' / f'{safe}.mkv')
        target, _ = QFileDialog.getSaveFileName(self, 'Speichern unter', default)
        if not target:
            return
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        duration_s = float(result.duration_s or 0)
        if duration_s > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.download_progress.emit(0)
        else:
            # Dauer unbekannt: unbestimmter Laufbalken
            self.progress.setRange(0, 0)
            self.download_progress.emit(self.PROGRESS_BUSY)
        self.progress.show()
        self._download_status(f'Lade {result.title} ...')
        run_bg(self._run_download(url, target, result.title, duration_s), self._download_failed)

    def _download_status(self, text: str) -> None:
        self.status.setText(text)
        self.activity.emit(text)

    def _download_failed(self, msg: str) -> None:
        self.progress.hide()
        self.download_progress.emit(self.PROGRESS_DONE)
        self._download_status(f'Download fehlgeschlagen: {msg}')

    async def _run_download(self, url: str, target: str, title: str, duration_s: float) -> None:
        def on_progress(fraction: float) -> None:
            pct = int(fraction * 100)
            self.progress.setValue(pct)
            self.download_progress.emit(pct)
            self._download_status(f'Download {title}: {pct} %')

        await run_ffmpeg(
            ['-i', url, '-c', 'copy', target],
            on_progress=on_progress,
            duration_hint_s=duration_s or None,
        )
        self.progress.hide()
        self.download_progress.emit(self.PROGRESS_DONE)
        self._download_status(f'Fertig: {target}')
