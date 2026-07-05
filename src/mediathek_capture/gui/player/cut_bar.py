"""Schnitt-/Aufnahmeleiste unter der Timeline.

Reine Oberfläche ohne Logik; das PlayerPanel verdrahtet die Knöpfe.
Modusabhängig sichtbar: Export-Zeile (geladene Aufnahme) bzw.
Livestream-Zeile (Qualität, Tonspur, Aufzeichnen bis, Aufnehmen).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import QDate, QDateTime, QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...models import Rendition
from .modes import PlayerMode

QUALITIES = ('best', '1080p', '720p', '540p', '360p', '270p')


def _to_qdatetime(dt: datetime) -> QDateTime:
    return QDateTime(QDate(dt.year, dt.month, dt.day), QTime(dt.hour, dt.minute))


class CutBar(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = QLabel("Keine Aufnahme geladen, in 'Aufnahmen' auf ✂ Schneiden klicken.")
        self.info.setWordWrap(True)

        self.in_btn = QPushButton('⟦ In setzen (I)')
        self.out_btn = QPushButton('Out setzen (O) ⟧')
        self.in_label = QLabel('In: -')
        self.out_label = QLabel('Out: -')
        self.goto_in_btn = QPushButton('→ In')
        self.goto_out_btn = QPushButton('→ Out')
        self.snap_label = QLabel('')
        self.snap_label.setWordWrap(True)

        marks = QHBoxLayout()
        for w in (
            self.in_btn,
            self.in_label,
            self.goto_in_btn,
            self.out_btn,
            self.out_label,
            self.goto_out_btn,
        ):
            marks.addWidget(w)
        marks.addStretch(1)

        # Export-Zeile (Modus SESSION)
        self.smart_check = QCheckBox('Framegenau (Smart-Cut: Ränder re-encodieren)')
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText('Dateiname des Schnitts (ohne Endung)')
        self.export_btn = QPushButton('✂ Schneiden && Exportieren')

        self.export_row = QWidget()
        export_lay = QHBoxLayout(self.export_row)
        export_lay.setContentsMargins(0, 0, 0, 0)
        export_lay.addWidget(self.smart_check)
        export_lay.addWidget(self.name_edit, 1)
        export_lay.addWidget(self.export_btn)

        # Livestream-Zeile (Modus LIVE/TIMESHIFT)
        self.quality_box = QComboBox()
        self.quality_box.addItems(list(QUALITIES))
        self.audio_box = QComboBox()
        self.audio_box.addItem('Ton: Standard', None)
        self.cache_check = QCheckBox('Cache')
        self.cache_check.setToolTip(
            'Beim Schauen die Segmente lokal speichern; eine spätere Aufnahme\n'
            'über denselben Zeitraum lädt sie nicht erneut herunter'
        )
        self.zoom_check = QCheckBox('Zoom')
        self.zoom_check.setToolTip(
            'Zweite, feiner skalierte Zeitleiste für einen wählbaren Ausschnitt;\n'
            'die Grenzen lassen sich am Trichter zwischen den Leisten ziehen'
        )
        self.until_check = QCheckBox('Aufzeichnen bis')
        self.until_edit = QDateTimeEdit()
        self.until_edit.setCalendarPopup(True)
        self.until_edit.setDisplayFormat('dd.MM.yyyy HH:mm')
        self.until_edit.setEnabled(False)
        self.until_check.toggled.connect(self.until_edit.setEnabled)
        self.plus30_btn = QPushButton('+30 min')
        self.plus30_btn.setToolTip('Aufzeichnen bis in 30 Minuten')
        self.plus30_btn.clicked.connect(self._until_plus_30)
        self.programme_end_btn = QPushButton('Sendungsende')
        self.programme_end_btn.setToolTip('Aufzeichnen bis zum Ende der laufenden Sendung (EPG)')
        self.live_edge_btn = QPushButton('⇥ Live')
        self.live_edge_btn.setToolTip('Zum Live-Ende springen')
        self.record_btn = QPushButton('⏺ Aufnehmen')

        self.live_row = QWidget()
        live_lay = QHBoxLayout(self.live_row)
        live_lay.setContentsMargins(0, 0, 0, 0)
        live_lay.addWidget(QLabel('Qualität:'))
        live_lay.addWidget(self.quality_box)
        live_lay.addWidget(self.audio_box)
        live_lay.addWidget(self.cache_check)
        live_lay.addWidget(self.zoom_check)
        live_lay.addWidget(self.until_check)
        live_lay.addWidget(self.until_edit)
        live_lay.addWidget(self.plus30_btn)
        live_lay.addWidget(self.programme_end_btn)
        live_lay.addStretch(1)
        live_lay.addWidget(self.live_edge_btn)
        live_lay.addWidget(self.record_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.info)
        layout.addLayout(marks)
        layout.addWidget(self.snap_label)
        layout.addWidget(self.export_row)
        layout.addWidget(self.live_row)
        self.set_mode(PlayerMode.IDLE)

    def set_mode(self, mode: PlayerMode) -> None:
        self.export_row.setVisible(mode is PlayerMode.SESSION)
        self.live_row.setVisible(mode in (PlayerMode.LIVE, PlayerMode.TIMESHIFT))

    def set_audio_options(self, audios: list[Rendition]) -> None:
        self.audio_box.clear()
        self.audio_box.addItem('Ton: Standard', None)
        for r in audios:
            self.audio_box.addItem(r.label, r.language)

    def until_datetime(self) -> datetime | None:
        """Gewähltes Aufnahme-Ende oder None (offen)."""
        if not self.until_check.isChecked():
            return None
        value = self.until_edit.dateTime().toPython()
        assert isinstance(value, datetime)
        return value.astimezone()

    def set_until(self, dt: datetime) -> None:
        self.until_check.setChecked(True)
        self.until_edit.setDateTime(_to_qdatetime(dt))

    def _until_plus_30(self) -> None:
        target = (datetime.now().astimezone() + timedelta(minutes=30)).replace(
            second=0, microsecond=0
        )
        self.set_until(target)
