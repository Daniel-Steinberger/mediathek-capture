"""GUI-Einstiegspunkt: Qt + qasync-Eventloop + mpv-Voraussetzungen.

Die GUI hält die Konsole frei: Python-Logging, Qt-Meldungen und die
stderr-Ausgaben von C-Bibliotheken (libmpv/ffmpeg) landen in einer
rotierenden Logdatei (siehe _setup_gui_logging/_redirect_stderr).
"""

from __future__ import annotations

import asyncio
import ctypes
import locale
import logging
import logging.handlers
import os
import sys
from pathlib import Path

import qasync
from PySide6.QtCore import QMessageLogContext, QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication

from ..storage.paths import data_dir, log_dir
from .icon import app_icon
from .main_window import MainWindow
from .services import AppServices

log = logging.getLogger(__name__)

_QT_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def _qt_message_handler(msg_type: QtMsgType, _ctx: QMessageLogContext, message: str) -> None:
    """Qt-Meldungen (z.B. QDBus-/Theme-Warnungen) ins Python-Logging umleiten."""
    logging.getLogger('qt').log(_QT_LEVELS.get(msg_type, logging.WARNING), '%s', message)


def _setup_gui_logging() -> Path:
    """Konsole freihalten: Root-Logging auf eine rotierende Datei umstellen.

    Ein von der CLI (-v) bereits gesetzter DEBUG-Level bleibt erhalten.
    """
    path = log_dir() / 'gui.log'
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=2_000_000, backupCount=3, encoding='utf-8'
    )
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)-7s %(name)s: %(message)s'))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    if root.level in (logging.NOTSET, logging.WARNING):  # WARNING = Python-Default
        root.setLevel(logging.INFO)
    qInstallMessageHandler(_qt_message_handler)
    return path


def _redirect_stderr(path: Path) -> None:
    """fd 2 in die Logdatei umbiegen.

    C-Bibliotheken (libmpv/ffmpeg, z.B. 'Cannot load libcuda.so.1') schreiben
    direkt auf den File-Deskriptor; nur ein dup2 fängt das ein. sys.stderr
    wrappt weiterhin fd 2 und folgt damit automatisch.
    """
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    os.dup2(fd, 2)
    os.close(fd)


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
    log_path = _setup_gui_logging()
    _redirect_stderr(log_path)
    print(f'Logdatei: {log_path}', flush=True)
    _prepare_environment()

    app = QApplication(sys.argv)
    app.setApplicationName('mediathek-capture')
    app.setWindowIcon(app_icon())

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    services = AppServices()
    window = MainWindow(services)
    window.show()

    with loop:
        loop.call_soon(services.start_background)
        return loop.run_forever()
