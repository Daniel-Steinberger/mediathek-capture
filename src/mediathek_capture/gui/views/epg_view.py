"""EPG-Ansicht: Tagesprogramm des gewählten Senders, Timer/Aufnahme daraus."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...models import Channel, EpgEntry
from ..services import AppServices, run_bg


class EpgView(QWidget):
    timer_created = Signal()

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.channel: Channel | None = None

        self.title_label = QLabel('Kein Sender gewählt')
        self.day_box = QComboBox()
        self.day_box.setToolTip('Programmtag wählen (bis 7 Tage voraus)')
        for i in range(8):
            d = datetime.now().astimezone().date() + timedelta(days=i)
            label = {0: 'Heute', 1: 'Morgen'}.get(i, f'{d:%a %d.%m.}')
            self.day_box.addItem(label, d)
        self.day_box.currentIndexChanged.connect(lambda _: self.reload())
        refresh_btn = QPushButton('Aktualisieren')
        refresh_btn.setToolTip('EPG-Daten neu vom Sender laden (Cache umgehen)')
        refresh_btn.clicked.connect(lambda: self.reload(force=True))

        top = QHBoxLayout()
        top.addWidget(self.title_label, 1)
        top.addWidget(self.day_box)
        top.addWidget(refresh_btn)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['Beginn', 'Ende', 'Titel', 'Untertitel'])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        self.record_btn = QPushButton('⏺ Aufnehmen / Timer anlegen')
        self.record_btn.setToolTip(
            'Läuft die Sendung bereits, wird sofort aufgenommen und der Anfang '
            'per Rückwärts-Probing nachgeladen; sonst wird ein Timer angelegt.'
        )
        self.record_btn.clicked.connect(self._record_selected)
        self.status = QLabel('')

        bottom = QHBoxLayout()
        bottom.addWidget(self.record_btn)
        bottom.addWidget(self.status, 1)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)

    def set_channel(self, channel: Channel) -> None:
        self.channel = channel
        self.title_label.setText(f'<b>{channel.name}</b>')
        self.reload()

    def reload(self, force: bool = False) -> None:
        if self.channel is None:
            return
        if not self.channel.epg_provider:
            self.table.setRowCount(0)
            self.status.setText('Für diesen Sender ist keine EPG-Quelle hinterlegt.')
            return
        day = self.day_box.currentData()
        self.status.setText('Lade EPG ...')
        run_bg(self._load(self.channel, day, force), self.status.setText)

    async def _load(self, channel: Channel, day: date, force: bool) -> None:
        entries = await self.services.epg_cache.get_day(
            self.services.client, self.services.monitor, channel, day, force=force
        )
        if channel is not self.channel or day != self.day_box.currentData():
            return  # inzwischen umgeschaltet
        self._fill(entries)
        self.status.setText(f'{len(entries)} Sendungen')

    def _fill(self, entries: list[EpgEntry]) -> None:
        now = datetime.now().astimezone()
        self.table.setRowCount(len(entries))
        for row, e in enumerate(entries):
            items = [
                QTableWidgetItem(f'{e.start.astimezone():%H:%M}'),
                QTableWidgetItem(f'{e.end.astimezone():%H:%M}'),
                QTableWidgetItem(e.title),
                QTableWidgetItem(e.subtitle or ''),
            ]
            for col, item in enumerate(items):
                item.setData(Qt.ItemDataRole.UserRole, e)
                if e.start <= now <= e.end:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.table.setItem(row, col, item)

    def _record_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0 or self.channel is None:
            return
        item = self.table.item(row, 0)
        if item is None:
            return
        entry: EpgEntry = item.data(Qt.ItemDataRole.UserRole)
        if not self.channel.master_url:
            self.status.setText('Dieser Sender hat keinen aufnehmbaren Livestream.')
            return
        # Einheitlicher Weg: Timer anlegen, der eingebaute Daemon startet
        # sofort, wenn die Sendung bereits läuft (inkl. Rückwärts-Erweitern).
        job = self.services.timer_manager.add(
            self.channel.id,
            entry.title,
            entry.start,
            entry.end,
            epg_ref={'title': entry.title, 'provider': entry.provider},
        )
        now = datetime.now().astimezone()
        if entry.start <= now:
            self.status.setText(f'Aufnahme läuft an (Timer {job.id}), Anfang wird nachgeladen.')
        else:
            self.status.setText(f'Timer {job.id} angelegt: {entry.start.astimezone():%a %H:%M}')
        self.timer_created.emit()
