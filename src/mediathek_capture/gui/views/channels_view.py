"""Senderliste mit Filter, Vorschau- und Aufnahme-Aktionen."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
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


class ChannelsView(QWidget):
    preview_requested = Signal(object)  # Channel
    record_requested = Signal(object, str)  # Channel, quality
    channel_selected = Signal(object)  # Channel

    QUALITIES = ('best', '1080p', '720p', '540p', '360p', '270p')

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText('Sender filtern ...')
        self.filter_edit.textChanged.connect(self._apply_filter)

        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self._on_double_click)
        self.list.currentItemChanged.connect(self._on_selection)

        self.quality_box = QComboBox()
        self.quality_box.addItems(list(self.QUALITIES))
        preview_btn = QPushButton('▶ Vorschau')
        preview_btn.clicked.connect(self._emit_preview)
        record_btn = QPushButton('⏺ Aufnehmen')
        record_btn.clicked.connect(self._emit_record)

        actions = QHBoxLayout()
        actions.addWidget(self.quality_box)
        actions.addWidget(preview_btn)
        actions.addWidget(record_btn)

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

    def selected_quality(self) -> str:
        return self.quality_box.currentText()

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

    def _emit_record(self) -> None:
        ch = self.selected_channel()
        if ch is not None and ch.master_url:
            self.record_requested.emit(ch, self.selected_quality())
