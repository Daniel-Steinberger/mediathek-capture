"""Transportleiste und Timeline mit In-/Out-Markern für den Player."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPolygon,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .mpv_widget import MpvWidget
from .timemap import NoMapper, TimeMapper


def fmt_time(seconds: float) -> str:
    s = max(0, int(seconds))
    ms = int((max(0.0, seconds) - s) * 1000)
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f'{h:d}:{m:02d}:{sec:02d}.{ms:03d}'


class TimelineWidget(QWidget):
    """Zeitleiste mit Abspielposition, In/Out-Markern, Keyframe-Ticks,
    heruntergeladenen Bereichen und optionalem EPG-Streifen."""

    seek_requested = Signal(float)
    zoom_align_start = Signal(float)  # Zoom-Anfang auf Sendungsanfang ausrichten
    zoom_align_end = Signal(float)  # Zoom-Ende auf Sendungsende ausrichten (ggf. Zukunft)

    BAR_H = 36
    EPG_H = 18
    ARROW_ZONE_PX = 18  # Klickzone der Ausricht-Pfeile am Blockrand

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(self.BAR_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)  # Hover-Tooltip mit Ausstrahlungszeit
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # Klick holt die Tastatur in den Player
        self.duration = 0.0
        self.position = 0.0
        self.mark_in: float | None = None
        self.mark_out: float | None = None
        self.keyframes: list[float] = []
        self.downloaded_ranges: list[tuple[float, float]] = []
        self.epg_blocks: list[tuple[float, float, str]] = []
        self.mapper: TimeMapper = NoMapper()
        # Sichtbereich (Zoom): None = volle Dauer; alle Daten bleiben in
        # globalen Timeline-Sekunden, nur die Abbildung x <-> t skaliert
        self.view_start = 0.0
        self.view_end: float | None = None

    def set_duration(self, d: float) -> None:
        self.duration = max(0.0, d)
        self.update()

    def set_position(self, p: float) -> None:
        self.position = p
        self.update()

    def set_marks(self, mark_in: float | None, mark_out: float | None) -> None:
        self.mark_in, self.mark_out = mark_in, mark_out
        self.update()

    def set_keyframes(self, times: list[float]) -> None:
        self.keyframes = times
        self.update()

    def set_downloaded_ranges(self, ranges: list[tuple[float, float]]) -> None:
        self.downloaded_ranges = ranges
        self.update()

    def set_epg_blocks(self, blocks: list[tuple[float, float, str]]) -> None:
        self.epg_blocks = blocks
        self.setMinimumHeight(self.BAR_H + (self.EPG_H if blocks else 0))
        self.update()

    def set_mapper(self, mapper: TimeMapper) -> None:
        self.mapper = mapper

    def set_view(self, start: float, end: float | None) -> None:
        """Sichtbaren Ausschnitt setzen (globale Sekunden); None-Ende = Dauer."""
        self.view_start = max(0.0, start)
        self.view_end = end
        self.update()

    def _view_range(self) -> tuple[float, float]:
        # Das Ende darf HINTER der Dauer liegen (noch nicht gesendeter
        # Zukunftsbereich, z.B. Ausrichtung auf ein Sendungsende)
        end = self.duration if self.view_end is None else self.view_end
        start = min(self.view_start, end)
        return start, end

    def _bar_height(self) -> int:
        return self.height() - (self.EPG_H if self.epg_blocks else 0)

    def _epg_block_at(self, t: float) -> tuple[float, float, str] | None:
        return next((b for b in self.epg_blocks if b[0] <= t < b[1]), None)

    def _view_eps(self) -> float:
        v0, v1 = self._view_range()
        return max(0.5, (v1 - v0) * 0.002)

    def _epg_label(self, block: tuple[float, float, str]) -> str:
        """Blocktitel mit Pfeilen für abgeschnittene/ausgerichtete Ränder."""
        v0, v1 = self._view_range()
        eps = self._view_eps()
        prefix = suffix = ''
        if abs(block[0] - v0) <= eps:
            prefix = '⇤ '
        elif block[0] < v0:
            prefix = '⇠ '
        if abs(block[1] - v1) <= eps:
            suffix = ' ⇥'
        elif block[1] > v1:
            suffix = ' ⇢'
        return f'{prefix}{block[2]}{suffix}'

    def _epg_block_rect_x(self, block: tuple[float, float, str]) -> tuple[int, int]:
        """Sichtbare x-Grenzen eines EPG-Blocks (auf das Widget geklemmt)."""
        x1 = max(self._x_for(block[0]), 0)
        x2 = min(self._x_for(block[1]), self.width() - 1)
        return x1, x2

    def _epg_arrow_hit(self, x: int, block: tuple[float, float, str]) -> tuple[str, float] | None:
        """Trifft der Klick die Pfeil-Klickzone eines abgeschnittenen Blocks?"""
        v0, v1 = self._view_range()
        eps = self._view_eps()
        bx1, bx2 = self._epg_block_rect_x(block)
        if bx2 - bx1 < 40:  # zu wenig Platz für Pfeile
            return None
        if block[0] < v0 - eps and x <= bx1 + self.ARROW_ZONE_PX:
            return ('start', block[0])
        if block[1] > v1 + eps and x >= bx2 - self.ARROW_ZONE_PX:
            return ('end', block[1])
        return None

    def tooltip_text_at(self, x: int, y: int = 0) -> str | None:
        """Tooltip-Text: Ausstrahlungszeit (falls zuordenbar), Position, Sendung."""
        if self.duration <= 0:
            return None
        t = self._t_for(x)
        wall = self.mapper.wall_time_for(t)
        head = fmt_time(t) if wall is None else f'{wall:%d.%m. %H:%M:%S} ({fmt_time(t)})'
        block = self._epg_block_at(t)
        if block is None:
            return head
        text = f'{head}\n{block[2]}'
        if y >= self._bar_height():  # Maus steht auf dem EPG-Streifen
            text += '\nKlick springt zum Sendungsanfang'
        return text

    def _x_for(self, t: float) -> int:
        v0, v1 = self._view_range()
        if self.duration <= 0 or v1 <= v0:
            return 0
        return int((t - v0) / (v1 - v0) * (self.width() - 1))

    def _t_for(self, x: int) -> float:
        v0, v1 = self._view_range()
        if self.width() <= 1 or v1 <= v0:
            return v0
        return v0 + max(0.0, min(1.0, x / (self.width() - 1))) * (v1 - v0)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.duration <= 0:
            return
        x, y = int(event.position().x()), int(event.position().y())
        if self.epg_blocks and y >= self._bar_height():
            block = self._epg_block_at(self._t_for(x))
            if block is None:
                return
            hit = self._epg_arrow_hit(x, block)
            if hit is not None:
                # Pfeil-Klick: Zoom-Grenze auf die Sendungsgrenze ausrichten
                kind, boundary = hit
                if kind == 'start':
                    self.zoom_align_start.emit(max(0.0, boundary))
                else:
                    self.zoom_align_end.emit(boundary)
                return
            # Klick auf den EPG-Streifen springt zum Sendungsanfang
            self.seek_requested.emit(max(0.0, min(block[0], self.duration)))
            return
        # der Zukunftsbereich (hinter der Live-Kante) ist nicht abspielbar
        self.seek_requested.emit(min(self._t_for(x), self.duration))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        in_bar = int(event.position().y()) < self._bar_height()
        if event.buttons() & Qt.MouseButton.LeftButton and self.duration > 0 and in_bar:
            self.seek_requested.emit(min(self._t_for(int(event.position().x())), self.duration))
        elif not event.buttons():
            text = self.tooltip_text_at(int(event.position().x()), int(event.position().y()))
            if text:
                QToolTip.showText(event.globalPosition().toPoint(), text, self)

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        w, h = self.width(), self.height()
        epg_h = self.EPG_H if self.epg_blocks else 0
        bar_h = h - epg_h
        p.fillRect(0, 0, w, bar_h, QColor('#202020'))

        # Zukunftsbereich (hinter der Live-Kante, noch nicht verfügbar):
        # schrumpft mit wachsender Dauer, bis er verschwindet
        _v0, v1 = self._view_range()
        if v1 > self.duration:
            x_avail = max(0, self._x_for(self.duration))
            p.fillRect(x_avail, 0, w - x_avail, bar_h, QColor('#33272e'))

        # bereits heruntergeladene Zeiträume (vorhandene Aufnahmen)
        for start, end in self.downloaded_ranges:
            x1, x2 = self._x_for(start), self._x_for(end)
            p.fillRect(min(x1, x2), 0, max(1, abs(x2 - x1)), bar_h, QColor('#2e4436'))

        # Auswahl zwischen In und Out
        if self.mark_in is not None or self.mark_out is not None:
            x1 = self._x_for(self.mark_in or 0.0)
            x2 = self._x_for(self.mark_out if self.mark_out is not None else self.duration)
            p.fillRect(min(x1, x2), 0, abs(x2 - x1), bar_h, QColor(70, 130, 180, 90))

        # Keyframe-Ticks (unten im Balken)
        p.setPen(QPen(QColor('#707070'), 1))
        for t in self.keyframes:
            x = self._x_for(t)
            p.drawLine(x, bar_h - 8, x, bar_h)

        # In/Out-Marker
        if self.mark_in is not None:
            x = self._x_for(self.mark_in)
            p.setPen(QPen(QColor('#4caf50'), 2))
            p.drawLine(x, 0, x, bar_h)
        if self.mark_out is not None:
            x = self._x_for(self.mark_out)
            p.setPen(QPen(QColor('#f44336'), 2))
            p.drawLine(x, 0, x, bar_h)

        # Abspielposition
        x = self._x_for(self.position)
        p.setPen(QPen(QColor('#ffffff'), 2))
        p.drawLine(x, 0, x, bar_h)

        # EPG-Streifen unter dem Balken
        if epg_h:
            p.fillRect(0, bar_h, w, epg_h, QColor('#26303c'))
            fm = p.fontMetrics()
            for i, block in enumerate(self.epg_blocks):
                bx1, bx2 = self._epg_block_rect_x(block)
                if bx2 <= bx1:
                    continue  # außerhalb des Sichtbereichs
                rect = QRect(bx1, bar_h, max(1, bx2 - bx1), epg_h)
                if i % 2 == 0:
                    p.fillRect(rect, QColor('#303a48'))
                if self._x_for(block[0]) >= 0:  # Trennlinie nur an echten Anfängen
                    p.setPen(QPen(QColor('#151b22'), 1))
                    p.drawLine(rect.left(), bar_h, rect.left(), h)
                p.setPen(QPen(QColor('#c0c8d0'), 1))
                label = self._epg_label(block) if rect.width() >= 40 else block[2]
                p.drawText(
                    rect.adjusted(4, 0, -2, 0),
                    Qt.AlignmentFlag.AlignVCenter,
                    fm.elidedText(label, Qt.TextElideMode.ElideRight, rect.width() - 6),
                )
        p.end()


class ZoomFunnelWidget(QWidget):
    """Trichter zwischen Zoom- und Hauptleiste: wählt den Zoom-Ausschnitt.

    Die beiden unteren Handle-Punkte markieren Start/Ende auf der vollen
    Zeitleiste und lassen sich per Drag verschieben; die Linien führen zu
    den oberen Ecken (= Ränder der Zoom-Leiste). Ein Ende von ``None``
    klebt an der Live-Kante und läuft mit der wachsenden Dauer mit.
    """

    range_changed = Signal(float, object)  # start, end (float | None = klebend)

    FUNNEL_H = 16
    DEFAULT_SPAN_S = 3600.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(self.FUNNEL_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            'Zoom-Ausschnitt: Grenzen mit der Maus ziehen.\n'
            'Rechte Grenze ganz rechts = läuft mit der Live-Kante mit'
        )
        self.duration = 0.0
        self.start = 0.0
        self.end: float | None = None  # None = klebend an der Live-Kante
        self._drag: str | None = None
        # solange der Nutzer nicht eingreift, folgt der Ausschnitt rollierend
        # der "letzten Stunde" (klebendes Ende, mitwandernder Anfang)
        self._user_adjusted = False

    def effective_end(self) -> float:
        return self.duration if self.end is None else self.end

    def _min_span(self) -> float:
        return max(30.0, self.duration * 0.01)

    def _snap_s(self) -> float:
        return max(10.0, self.duration * 0.02)

    def set_duration(self, d: float) -> None:
        """Dauer nachziehen; klebendes Ende folgt, festes bleibt stehen."""
        if d <= 0 or d == self.duration:
            return
        before = (self.start, self.effective_end())
        self.duration = d
        if not self._user_adjusted:
            # Default-Ausschnitt (rollierend die letzte Stunde), bis der
            # Nutzer die Grenzen selbst gezogen/ausgerichtet hat
            self.start = max(0.0, d - self.DEFAULT_SPAN_S)
        self.start = min(self.start, max(0.0, d - self._min_span()))
        # ein festes Ende darf HINTER der Dauer liegen (Zukunftsbereich,
        # z.B. Ausrichtung auf ein Sendungsende) und bleibt dann stehen
        if (self.start, self.effective_end()) != before:
            self.range_changed.emit(self.start, self.end)
        self.update()

    def reset_default(self) -> None:
        """Default-Ausschnitt: die letzte Stunde, Ende klebend, rollierend."""
        self._user_adjusted = False
        self.start = max(0.0, self.duration - self.DEFAULT_SPAN_S)
        self.end = None
        self.range_changed.emit(self.start, self.end)
        self.update()

    def _x_for(self, t: float) -> int:
        if self.duration <= 0:
            return 0
        return int(t / self.duration * (self.width() - 1))

    def _t_for(self, x: int) -> float:
        if self.width() <= 1:
            return 0.0
        return max(0.0, min(1.0, x / (self.width() - 1))) * self.duration

    def align_start(self, t: float) -> None:
        """Zoom-Anfang exakt auf eine Sendungsgrenze legen."""
        self._user_adjusted = True
        self.start = max(0.0, min(t, self.effective_end() - self._min_span()))
        self.range_changed.emit(self.start, self.end)
        self.update()

    def align_end(self, t: float) -> None:
        """Zoom-Ende exakt auf eine Sendungsgrenze legen (darf in der Zukunft liegen)."""
        self._user_adjusted = True
        self.end = max(t, self.start + self._min_span())
        self.range_changed.emit(self.start, self.end)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        w, h = self.width(), self.height()
        if self.duration <= 0:
            p.end()
            return
        x1 = self._x_for(self.start)
        x2 = min(self._x_for(self.effective_end()), w - 1)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        def s_curve(x_bottom: int, x_top: int) -> QPainterPath:
            # kurzer senkrechter Anlauf, dann S-förmig zur oberen Ecke
            lead = 3.0
            mid = h / 2.0
            path = QPainterPath(QPointF(x_bottom, h - 1))
            path.lineTo(x_bottom, h - 1 - lead)
            path.cubicTo(QPointF(x_bottom, mid), QPointF(x_top, mid), QPointF(x_top, lead))
            path.lineTo(x_top, 0)
            return path

        left = s_curve(x1, 0)
        fill = QPainterPath(left)
        fill.lineTo(w - 1, 0)  # obere Kante
        # rechte S-Kurve rückwärts (von oben nach unten)
        fill.lineTo(w - 1, 3.0)
        fill.cubicTo(QPointF(w - 1, h / 2.0), QPointF(x2, h / 2.0), QPointF(x2, h - 4.0))
        fill.lineTo(x2, h - 1)
        fill.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.fillPath(fill, QColor(70, 130, 180, 60))
        pen = QPen(QColor('#4682b4'), 2)
        p.strokePath(left, pen)
        p.strokePath(s_curve(x2, w - 1), pen)
        # Griff-Dreiecke an den unteren Handle-Punkten
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('#87b7dd' if self.end is None else '#4682b4'))
        for x in (x1, x2):
            p.drawPolygon(QPolygon([QPoint(x - 5, h - 1), QPoint(x + 5, h - 1), QPoint(x, h - 9)]))
        p.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.duration <= 0:
            return
        x = int(event.position().x())
        d_start = abs(x - self._x_for(self.start))
        d_end = abs(x - min(self._x_for(self.effective_end()), self.width() - 1))
        self._drag = 'start' if d_start <= d_end else 'end'
        self._apply_drag(x)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._apply_drag(int(event.position().x()))

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._drag = None

    def _apply_drag(self, x: int) -> None:
        self._user_adjusted = True
        t = self._t_for(x)
        if self._drag == 'start':
            self.start = max(0.0, min(t, self.effective_end() - self._min_span()))
        else:
            if t >= self.duration - self._snap_s():
                self.end = None  # ganz rechts -> wieder klebend
            else:
                self.end = max(t, self.start + self._min_span())
        self.range_changed.emit(self.start, self.end)
        self.update()


class TransportBar(QWidget):
    """Play/Pause, Frame-Steps, Mute, Maximieren/Vollbild, Zeitanzeige."""

    fullscreen_toggled = Signal()
    maximize_toggled = Signal()
    duration_updated = Signal(float)  # nach min_duration-Klemmung

    def __init__(self, player: MpvWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.player = player
        self.timeline = TimelineWidget()
        # weitere versorgte Zeitleisten (z.B. die Zoom-Leiste des Panels)
        self.timelines: list[TimelineWidget] = [self.timeline]
        # Umleitbar: im Timeshift-Modus fängt das PlayerPanel Seeks ab
        # (Wechsel Live-URL <-> Timeshift-Playlist)
        self.seek_handler: Callable[[float], None] = self.player.seek
        self.timeline.seek_requested.connect(lambda t: self.seek_handler(t))
        self.relative_seek_handler: Callable[[float], None] = self.player.seek_relative
        # Anzeige-Versatz: läuft unter dem Timeshift noch die Live-URL,
        # entspricht mpv-Position 0 nicht dem Timeline-Anfang
        self.position_offset = 0.0

        self.play_btn = QPushButton('⏯')
        self.play_btn.setFixedWidth(40)
        self.play_btn.setToolTip('Pause/Weiter (Leertaste)')
        self.play_btn.clicked.connect(self.player.toggle_pause)
        back_frame = QPushButton('◀|')
        back_frame.setToolTip('Ein Frame zurück (,)')
        back_frame.setFixedWidth(36)
        back_frame.clicked.connect(lambda: self.player.frame_step(backwards=True))
        fwd_frame = QPushButton('|▶')
        fwd_frame.setToolTip('Ein Frame vor (.)')
        fwd_frame.setFixedWidth(36)
        fwd_frame.clicked.connect(lambda: self.player.frame_step())
        back5 = QPushButton('-5s')
        back5.setFixedWidth(40)
        back5.setToolTip('5 Sekunden zurück (Pfeil links)')
        back5.clicked.connect(lambda: self.relative_seek_handler(-5))
        fwd5 = QPushButton('+5s')
        fwd5.setFixedWidth(40)
        fwd5.setToolTip('5 Sekunden vor (Pfeil rechts)')
        fwd5.clicked.connect(lambda: self.relative_seek_handler(5))
        self.mute_btn = QPushButton('🔇')
        self.mute_btn.setFixedWidth(36)
        self.mute_btn.setToolTip('Stummschalten (M)')
        self.mute_btn.clicked.connect(self.player.toggle_mute)
        self.maximize_btn = QPushButton('🗖')
        self.maximize_btn.setFixedWidth(36)
        self.maximize_btn.setToolTip('Player maximieren (rahmenloses Fenster mit Bedienelementen)')
        self.maximize_btn.clicked.connect(self.maximize_toggled)
        self.fullscreen_btn = QPushButton('⛶')
        self.fullscreen_btn.setFixedWidth(36)
        self.fullscreen_btn.setToolTip('Vollbild, nur Bild (F), Esc beendet')
        self.fullscreen_btn.clicked.connect(self.fullscreen_toggled)

        self.time_label = QLabel('0:00:00.000 / 0:00:00.000')
        self.time_label.setStyleSheet('font-family: monospace;')

        buttons = QHBoxLayout()
        for btn in (
            self.play_btn,
            back5,
            back_frame,
            fwd_frame,
            fwd5,
            self.mute_btn,
            self.maximize_btn,
            self.fullscreen_btn,
        ):
            buttons.addWidget(btn)
        buttons.addStretch(1)
        buttons.addWidget(self.time_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.timeline)
        layout.addLayout(buttons)

        self._duration = 0.0
        # Untergrenze für die Timeline-Dauer: beim Timeshift ist die von der
        # Quelle gemeldete Dauer maßgeblich, mpv hinkt der Live-Kante hinterher
        self.min_duration = 0.0
        self.player.position_changed.connect(self._on_position, Qt.ConnectionType.QueuedConnection)
        self.player.duration_changed.connect(self._on_duration, Qt.ConnectionType.QueuedConnection)

    def _on_position(self, pos: float) -> None:
        shown = pos + self.position_offset
        for timeline in self.timelines:
            timeline.set_position(shown)
        self.time_label.setText(f'{fmt_time(shown)} / {fmt_time(self._duration)}')

    def _on_duration(self, dur: float) -> None:
        self._duration = max(dur, self.min_duration)
        for timeline in self.timelines:
            timeline.set_duration(self._duration)
        self.duration_updated.emit(self._duration)
