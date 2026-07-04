"""Schnitt-/Aufnahmeleiste unter der Timeline: In/Out, Snap-Info, Export.

Reine Oberfläche ohne Logik; das PlayerPanel verdrahtet die Knöpfe.
Die Livestream-Zeile (Qualität, Tonspur, Aufzeichnen bis) folgt in einer
späteren Etappe.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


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

        self.smart_check = QCheckBox('Framegenau (Smart-Cut: Ränder re-encodieren)')
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText('Dateiname des Schnitts (ohne Endung)')
        self.export_btn = QPushButton('✂ Schneiden && Exportieren')
        self.status = QLabel('')

        export_row = QHBoxLayout()
        export_row.addWidget(self.smart_check)
        export_row.addWidget(self.name_edit, 1)
        export_row.addWidget(self.export_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.info)
        layout.addLayout(marks)
        layout.addWidget(self.snap_label)
        layout.addLayout(export_row)
        layout.addWidget(self.status)
