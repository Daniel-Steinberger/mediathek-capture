"""GUI-Einstiegspunkt: Qt + qasync-Eventloop + mpv-Voraussetzungen."""

from __future__ import annotations

import asyncio
import ctypes
import locale
import logging
import os
import sys

import qasync
from PySide6.QtWidgets import QApplication

from ..storage.paths import data_dir
from .main_window import MainWindow
from .services import AppServices

log = logging.getLogger(__name__)


def _preload_local_syslibs() -> None:
    """Lokal entpackte Systembibliotheken vorladen (Betrieb ohne Root).

    Fehlende Bibliotheken (z.B. libxcb-cursor0 für das Qt-xcb-Plugin) können
    ohne Root-Rechte nach ~/.local/share/mediathek-capture/libmpv/ entpackt
    werden (apt-get download + dpkg-deb -x); hier werden sie per RTLD_GLOBAL
    vorgeladen, damit dlopen sie über den SONAME findet.
    """
    libdir = data_dir() / 'libmpv'
    if not libdir.is_dir():
        return
    for so in sorted(libdir.glob('*.so.*')):
        if so.name.count('.') > 2:  # nur SONAME-Dateien (z.B. .so.0), keine .so.0.0.0
            continue
        try:
            ctypes.CDLL(str(so), mode=ctypes.RTLD_GLOBAL)
            log.debug('Vorab geladen: %s', so.name)
        except OSError as e:
            log.warning('Konnte %s nicht laden: %s', so.name, e)


def _prepare_environment() -> None:
    """Muss vor der QApplication-Erzeugung laufen (nicht nur vor dem Import)."""
    # mpv-wid-Embedding braucht X11; unter Wayland via XWayland erzwingen
    if os.environ.get('XDG_SESSION_TYPE') == 'wayland':
        os.environ.setdefault('QT_QPA_PLATFORM', 'xcb')
    # mpv verlangt LC_NUMERIC=C (Dezimalpunkt)
    locale.setlocale(locale.LC_NUMERIC, 'C')
    _preload_local_syslibs()


def run_gui() -> int:  # pragma: no cover - startet den blockierenden Qt-Eventloop
    _prepare_environment()

    app = QApplication(sys.argv)
    app.setApplicationName('mediathek-capture')

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    services = AppServices()
    window = MainWindow(services)
    window.show()

    with loop:
        loop.call_soon(services.start_background)
        return loop.run_forever()
