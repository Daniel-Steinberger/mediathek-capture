"""Timer-Verwaltung: geplante Aufnahmen anzeigen, anlegen, löschen."""

from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import QDate, QDateTime, Qt, QTime, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...channels import all_channels
from ..services import AppServices

REFRESH_MS = 3000


def _to_qdatetime(dt: datetime) -> QDateTime:
    return QDateTime(QDate(dt.year, dt.month, dt.day), QTime(dt.hour, dt.minute))


class TimerDialog(QDialog):
    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle('Timer anlegen')
        self.services = services

        self.channel_box = QComboBox()
        self.channel_box.setToolTip('Sender für die geplante Aufnahme')
        for ch in all_channels():
            if ch.master_url:
                self.channel_box.addItem(ch.name, ch.id)
        self.title_edit = QLineEdit()
        self.title_edit.setToolTip('Titel der Aufnahme (leer: Sender + Startzeit)')
        now = datetime.now().astimezone()
        start_default = (now + timedelta(minutes=5)).replace(second=0, microsecond=0)
        self.start_edit = QDateTimeEdit(_to_qdatetime(start_default))
        self.start_edit.setToolTip('Sendungsbeginn (der Vorlauf startet die Aufnahme früher)')
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat('dd.MM.yyyy HH:mm')
        self.end_edit = QDateTimeEdit(_to_qdatetime(start_default + timedelta(minutes=45)))
        self.end_edit.setToolTip('Sendungsende (der Nachlauf lässt die Aufnahme länger laufen)')
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat('dd.MM.yyyy HH:mm')
        self.pre_spin = QSpinBox()
        self.pre_spin.setToolTip('Sicherheitspuffer: so viele Minuten vor dem Beginn starten')
        self.pre_spin.setRange(0, 120)
        self.pre_spin.setValue(services.cfg.pre_pad_s // 60)
        self.pre_spin.setSuffix(' min früher')
        self.post_spin = QSpinBox()
        self.post_spin.setToolTip('Sicherheitspuffer: so viele Minuten nach dem Ende stoppen')
        self.post_spin.setRange(0, 180)
        self.post_spin.setValue(services.cfg.post_pad_s // 60)
        self.post_spin.setSuffix(' min länger')
        self.quality_box = QComboBox()
        self.quality_box.setToolTip('Videoqualität der Aufnahme (best = höchste Bandbreite)')
        self.quality_box.addItems(['best', '1080p', '720p', '540p', '360p'])

        form = QFormLayout(self)
        form.addRow('Sender:', self.channel_box)
        form.addRow('Titel:', self.title_edit)
        form.addRow('Beginn:', self.start_edit)
        form.addRow('Ende:', self.end_edit)
        form.addRow('Vorlauf:', self.pre_spin)
        form.addRow('Nachlauf:', self.post_spin)
        form.addRow('Qualität:', self.quality_box)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        for standard, tip in (
            (QDialogButtonBox.StandardButton.Ok, 'Timer anlegen'),
            (QDialogButtonBox.StandardButton.Cancel, 'Abbrechen, keinen Timer anlegen'),
        ):
            btn = buttons.button(standard)
            assert btn is not None  # Standard-Buttons existieren immer
            btn.setToolTip(tip)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def create_timer(self) -> None:
        start_py = self.start_edit.dateTime().toPython()
        end_py = self.end_edit.dateTime().toPython()
        assert isinstance(start_py, datetime) and isinstance(end_py, datetime)
        start = start_py.astimezone()
        end = end_py.astimezone()
        channel_id = self.channel_box.currentData()
        title = (
            self.title_edit.text().strip()
            or f'{self.channel_box.currentText()} {start:%d.%m. %H:%M}'
        )
        self.services.timer_manager.add(
            channel_id,
            title,
            start,
            end,
            pre_pad_s=self.pre_spin.value() * 60,
            post_pad_s=self.post_spin.value() * 60,
            quality=self.quality_box.currentText(),
        )


class TimersView(QWidget):
    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Status', 'Sender', 'Beginn', 'Ende', 'Titel'])
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        add_btn = QPushButton('+ Timer anlegen')
        add_btn.setToolTip('Neue geplante Aufnahme anlegen')
        add_btn.clicked.connect(self._add)
        del_btn = QPushButton('🗑 Löschen')
        del_btn.setToolTip('Ausgewählten Timer entfernen (laufende Aufnahme wird abgebrochen)')
        del_btn.clicked.connect(self._delete)
        self.status = QLabel('')
        buttons = QHBoxLayout()
        buttons.addWidget(add_btn)
        buttons.addWidget(del_btn)
        buttons.addWidget(self.status, 1)

        layout = QVBoxLayout(self)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)

        self.services.timer_event.connect(lambda *_: self.refresh())
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def refresh(self) -> None:
        by_id = {c.id: c for c in all_channels()}
        jobs = self.services.timer_manager.list_jobs()
        self.table.setRowCount(len(jobs))
        state_icons = {
            'scheduled': '🕐',
            'running': '⏺',
            'done': '✔',
            'failed': '✘',
            'missed': '⚠',
        }
        for row, j in enumerate(jobs):
            name = by_id[j.channel_id].name if j.channel_id in by_id else j.channel_id
            cells = [
                f'{state_icons.get(j.state, "")} {j.state}',
                name,
                f'{j.start.astimezone():%a %d.%m. %H:%M}',
                f'{j.end.astimezone():%H:%M}',
                j.title,
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, j.id)
                self.table.setItem(row, col, item)

    def _add(self) -> None:
        dialog = TimerDialog(self.services, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            dialog.create_timer()
            self.refresh()

    def _delete(self) -> None:
        item = self.table.currentItem()
        if item is None:
            return
        try:
            self.services.timer_manager.remove(item.data(Qt.ItemDataRole.UserRole))
        except KeyError as e:
            self.status.setText(str(e))
        self.refresh()
