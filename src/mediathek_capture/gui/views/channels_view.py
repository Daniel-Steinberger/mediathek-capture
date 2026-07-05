"""Senderliste mit Filter und Livestream-Aktion.

Aufnahme und Qualitäts-/Tonspurwahl liegen in der Player-Steuerung
(CutBar im PlayerPanel).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...channels import all_channels
from ...models import Channel


class FilterLineEdit(QLineEdit):
    """Suchfeld, das den Fokus nur auf Wunsch nimmt und per Esc wieder abgibt.

    Tastatureingaben sollen standardmäßig beim Player landen; fokussiert
    wird das Feld per Klick oder Strg+F (MainWindow), Esc entfokussiert.
    """

    escape_pressed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setToolTip(
            'Senderliste filtern; Strg+F fokussiert, Esc gibt die Tastatur an den Player'
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.clearFocus()
            self.escape_pressed.emit()
            return
        super().keyPressEvent(event)


class ChannelsView(QWidget):
    preview_requested = Signal(object)  # Channel
    channel_selected = Signal(object)  # Channel

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.filter_edit = FilterLineEdit()
        self.filter_edit.setPlaceholderText('Sender filtern ... (Strg+F)')
        self.filter_edit.textChanged.connect(self._apply_filter)

        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self._on_double_click)
        self.list.currentItemChanged.connect(self._on_selection)

        self.live_btn = QPushButton('▶ Livestream')
        self.live_btn.setToolTip(
            'Livestream des gewählten Senders im Player starten/stoppen\n'
            '(auch per Doppelklick auf den Sender)'
        )
        self.live_btn.clicked.connect(self._emit_preview)

        actions = QHBoxLayout()
        actions.addWidget(self.live_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.filter_edit)
        layout.addWidget(self.list, 1)
        layout.addLayout(actions)

        self._populate()

    def _populate(self) -> None:
        self.list.clear()
        last_group = None
        for ch in all_channels():
            if ch.group != last_group:
                header = QListWidgetItem(f'- {ch.group or "Sonstige"} -')
                header.setFlags(Qt.ItemFlag.NoItemFlags)
                self.list.addItem(header)
                last_group = ch.group
            item = QListWidgetItem(ch.name if ch.master_url else f'{ch.name} (nur EPG)')
            item.setData(Qt.ItemDataRole.UserRole, ch)
            self.list.addItem(item)

    def _apply_filter(self, text: str) -> None:
        needle = text.casefold()
        for i in range(self.list.count()):
            item = self.list.item(i)
            ch = item.data(Qt.ItemDataRole.UserRole)
            if ch is None:
                item.setHidden(bool(needle))
            else:
                item.setHidden(needle not in ch.name.casefold())

    def selected_channel(self) -> Channel | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def set_live_running(self, running: bool) -> None:
        self.live_btn.setText('⏹ Livestream stoppen' if running else '▶ Livestream')

    def _on_selection(self, item: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
            self.channel_selected.emit(item.data(Qt.ItemDataRole.UserRole))

    def _on_double_click(self, item: QListWidgetItem) -> None:
        ch = item.data(Qt.ItemDataRole.UserRole)
        if ch is not None and ch.master_url:
            self.preview_requested.emit(ch)

    def _emit_preview(self) -> None:
        ch = self.selected_channel()
        if ch is not None and ch.master_url:
            self.preview_requested.emit(ch)
