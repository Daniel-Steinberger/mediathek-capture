"""Aufnahmen-Verwaltung: Status, Fortschritt, Erweitern, Export, Schnitt."""

from __future__ import annotations

import shutil
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...ffmpeg.concat import build_preview, export_session
from ...recorder.extend import ExtendError, extend_back, extend_forward
from ..services import AppServices, run_bg

REFRESH_MS = 3000


class RecordingsView(QWidget):
    play_requested = Signal(str)  # Pfad zu einer Datei
    cut_requested = Signal(str)  # session_id

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Aufnahme', 'Status', 'Video', 'Audio', 'Fehlend'])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        buttons = QHBoxLayout()
        self._add_btn(
            buttons,
            '▶ Abspielen',
            self._play,
            'Vorschau der Aufnahme bauen und im Player abspielen',
        )
        self._add_btn(buttons, '⏹ Stoppen', self._stop, 'Laufende Aufnahme sauber beenden')
        self._add_btn(
            buttons,
            '⏪ Vorne erweitern',
            self._extend_back,
            'Verpassten Anfang nachladen (per CDN-Probing in die Vergangenheit)',
        )
        self._add_btn(
            buttons,
            '⏩ Hinten erweitern',
            self._extend_forward,
            'Bereits gesendetes Material hinten anhängen',
        )
        self._add_btn(
            buttons, '✂ Schneiden', self._cut, 'Aufnahme zum Schneiden in den Player laden'
        )
        self._add_btn(
            buttons, '💾 Exportieren', self._export, 'Aufnahme verlustfrei zu MKV zusammenbauen'
        )
        self._add_btn(
            buttons, '🗑 Löschen', self._delete, 'Aufnahme samt Segment-Cache endgültig entfernen'
        )
        buttons.addStretch(1)

        self.status = QLabel('')
        layout = QVBoxLayout(self)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)
        layout.addWidget(self.status)

        self.services.recording_progress.connect(lambda *_: self.refresh())
        self.services.recording_finished.connect(lambda *_: self.refresh())

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def _add_btn(
        self, layout: QHBoxLayout, text: str, slot: Callable[[], None], tooltip: str
    ) -> None:
        btn = QPushButton(text)
        btn.setToolTip(tooltip)
        btn.clicked.connect(slot)
        layout.addWidget(btn)

    # --- Anzeige ---

    def refresh(self) -> None:
        selected = self.selected_id()
        sessions = self.services.store.list_sessions()
        self.table.setRowCount(len(sessions))
        for row, s in enumerate(reversed(sessions)):
            coverage = {}
            for kind, _ in s.tracks:
                coverage[kind] = self.services.store.coverage(s.id, kind)
            vd = coverage.get('video', (0, 0, 0))
            ad = coverage.get('audio', (0, 0, 0))
            status = s.status
            if self.services.is_recording(s.id):
                status = '● recording'
            cells = [
                s.title or s.id,
                status,
                f'{vd[0]}/{vd[2]}',
                f'{ad[0]}/{ad[2]}' if s.audio else '-',
                str(vd[1] + ad[1]) if (vd[1] + ad[1]) else '',
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, s.id)
                self.table.setItem(row, col, item)
        if selected:
            self._reselect(selected)

    def _reselect(self, session_id: str) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == session_id:
                self.table.selectRow(row)
                return

    def selected_id(self) -> str | None:
        item = self.table.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    # --- Aktionen ---

    def _play(self) -> None:
        sid = self.selected_id()
        if not sid:
            return
        self.status.setText('Baue Vorschau ...')
        run_bg(self._build_and_play(sid), self.status.setText)

    async def _build_and_play(self, sid: str) -> None:
        session = self.services.store.load(sid)
        preview = await build_preview(session, self.services.store)
        self.status.setText(f'Spiele {preview.name}')
        self.play_requested.emit(str(preview))

    def _stop(self) -> None:
        sid = self.selected_id()
        if sid:
            self.services.stop_recording(sid)
            self.status.setText('Aufnahme wird beendet ...')

    def _extend_back(self) -> None:
        sid = self.selected_id()
        if not sid:
            return
        minutes, ok = QInputDialog.getInt(
            self,
            'Vorne erweitern',
            'Minuten in die Vergangenheit (per CDN-Probing):',
            30,
            1,
            720,
        )
        if not ok:
            return
        self.status.setText(f'Erweitere um {minutes} min nach vorn (Probing) ...')
        run_bg(self._do_extend(sid, back_s=minutes * 60), self.status.setText)

    def _extend_forward(self) -> None:
        sid = self.selected_id()
        if not sid:
            return
        minutes, ok = QInputDialog.getInt(
            self,
            'Hinten erweitern',
            'Minuten anhängen (bereits gesendet):',
            10,
            1,
            720,
        )
        if not ok:
            return
        self.status.setText(f'Erweitere um {minutes} min nach hinten ...')
        run_bg(self._do_extend(sid, forward_s=minutes * 60), self.status.setText)

    async def _do_extend(self, sid: str, back_s: int = 0, forward_s: int = 0) -> None:
        session = self.services.store.load(sid)
        try:
            if back_s:
                results = await extend_back(
                    session,
                    self.services.store,
                    self.services.client,
                    self.services.monitor,
                    self.services.cfg,
                    seconds=back_s,
                )
            else:
                results = await extend_forward(
                    session,
                    self.services.store,
                    self.services.client,
                    self.services.monitor,
                    self.services.cfg,
                    seconds=forward_s,
                )
        except ExtendError as e:
            self.status.setText(str(e))
            return
        added = sum(a for a, _ in results.values())
        missing = sum(m for _, m in results.values())
        note = f', {missing} nicht mehr verfügbar' if missing else ''
        self.status.setText(f'+{added} Segmente{note}. Vorschau/Export neu bauen!')
        self.refresh()

    def _export(self) -> None:
        sid = self.selected_id()
        if not sid:
            return
        self.status.setText('Exportiere ...')
        run_bg(self._do_export(sid), self.status.setText)

    async def _do_export(self, sid: str) -> None:
        session = self.services.store.load(sid)
        out = await export_session(
            session,
            self.services.store,
            on_progress=lambda p: self.status.setText(f'Export: {p * 100:.0f} %'),
        )
        self.status.setText(f'Export fertig: {out}')

    def _cut(self) -> None:
        sid = self.selected_id()
        if sid:
            self.cut_requested.emit(sid)

    def _delete(self) -> None:
        sid = self.selected_id()
        if not sid:
            return
        if self.services.is_recording(sid):
            self.status.setText('Erst die Aufnahme stoppen.')
            return
        answer = QMessageBox.question(
            self,
            'Aufnahme löschen',
            f'Session {sid} inklusive aller Segmente löschen?',
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        shutil.rmtree(self.services.store.path(sid), ignore_errors=True)
        self.refresh()
        self.status.setText('Gelöscht.')
