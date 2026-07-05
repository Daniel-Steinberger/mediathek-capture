"""Anwendungs-Icon: Rekorder-Gehäuse mit Timer-Uhr, Play-Dreieck und Aufnahmepunkt.

Das Icon wird zur Laufzeit mit QPainter in mehreren Größen gerendert
(kein Bild-Asset, kein QtSvg nötig). Dieselbe Geometrie liegt als
``data/icon.svg`` im Paket, für Zwecke außerhalb von Qt (z.B. eine
.desktop-Datei). Für sehr kleine Größen (Taskleiste, 16 px) werden Uhr,
Dreieck und Punkt leicht vergrößert, damit sie getrennt lesbar bleiben.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

SLATE = QColor('#3a4552')
LIGHT = QColor('#e9eef3')
RED = QColor('#e0352b')

ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def _paint(size: int) -> QPixmap:
    """Icon-Geometrie (64er-Raster wie in data/icon.svg) in ein Pixmap malen."""
    small = size <= 20  # kräftigere Glyphen für die Taskleiste
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 64.0, size / 64.0)

    # Gehäuse (eher rechteckig)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(SLATE)
    p.drawRoundedRect(QRectF(6, 14, 52, 36), 4, 4)

    # Timer-Uhr links
    clock_r = 10.5 if small else 10.0
    p.setBrush(LIGHT)
    p.drawEllipse(QPointF(21, 32), clock_r, clock_r)
    pen = QPen(SLATE, 3.4 if small else 2.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPolyline([QPointF(21, 32 - clock_r + 3.2), QPointF(21, 32), QPointF(27.5, 32)])

    # rechts übereinander: Play-Dreieck und Aufnahmepunkt
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(LIGHT)
    if small:
        p.drawPolygon(QPolygonF([QPointF(38.5, 17.5), QPointF(49.5, 23.5), QPointF(38.5, 29.5)]))
    else:
        p.drawPolygon(QPolygonF([QPointF(39, 18.5), QPointF(49, 24), QPointF(39, 29.5)]))
    p.setBrush(RED)
    rec_r = 6.2 if small else 5.4
    p.drawEllipse(QPointF(43.5, 41), rec_r, rec_r)

    p.end()
    return pixmap


def app_icon() -> QIcon:
    """Anwendungs-Icon für Fenster und Taskleiste in allen gängigen Größen."""
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(_paint(size))
    return icon
