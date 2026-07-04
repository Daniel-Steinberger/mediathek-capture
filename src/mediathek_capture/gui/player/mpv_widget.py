"""Eingebetteter mpv-Player (python-mpv, wid-Embedding).

Benötigt libmpv (Ubuntu: ``sudo apt install libmpv2``). Fehlt die Bibliothek,
zeigt das Widget einen Hinweis an und die restliche GUI funktioniert normal.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import locale
import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ...storage.paths import data_dir

log = logging.getLogger(__name__)


def _preload_local_libmpv() -> None:
    """Fallback ohne Root-Rechte: lokal entpacktes libmpv laden.

    Ist libmpv nicht systemweit installiert (sudo apt install libmpv2), aber
    unter ~/.local/share/mediathek-capture/libmpv/ abgelegt, wird es per
    RTLD_GLOBAL vorgeladen; der anschließende dlopen per SONAME in python-mpv
    findet dann die bereits geladene Bibliothek.
    """
    if ctypes.util.find_library('mpv'):
        return  # systemweit vorhanden

    candidates = sorted((data_dir() / 'libmpv').glob('libmpv.so.*'))
    if not candidates:
        return
    ctypes.CDLL(str(candidates[-1]), mode=ctypes.RTLD_GLOBAL)
    original = ctypes.util.find_library

    def find_library_with_local_mpv(name: str) -> str | None:
        return 'libmpv.so.2' if name == 'mpv' else original(name)

    # setattr statt Zuweisung: Modul-Funktionsattribute sind laut Stubs final
    setattr(ctypes.util, 'find_library', find_library_with_local_mpv)  # noqa: B010


try:
    locale.setlocale(locale.LC_NUMERIC, 'C')  # zwingend vor mpv-Import/-Init
    _preload_local_libmpv()
    import mpv

    MPV_AVAILABLE = True
    MPV_ERROR = ''
except (ImportError, OSError) as e:  # libmpv.so fehlt
    MPV_AVAILABLE = False
    MPV_ERROR = str(e)


class MpvWidget(QWidget):
    """Videofläche mit eingebettetem mpv."""

    position_changed = Signal(float)  # Sekunden
    duration_changed = Signal(float)
    playing_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setStyleSheet('background-color: black;')
        self.setMinimumSize(320, 180)
        self.mpv: 'mpv.MPV | None' = None
        self._current_source: str | None = None

        if not MPV_AVAILABLE:
            layout = QVBoxLayout(self)
            hint = QLabel(
                'libmpv nicht gefunden, Video-Vorschau deaktiviert.\n'
                'Installation: sudo apt install libmpv2'
            )
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint.setStyleSheet('color: white;')
            layout.addWidget(hint)
            return

        # Qt setzt bei der QApplication-Erzeugung LC_ALL neu (setlocale(LC_ALL,
        # "")) und stellt damit LC_NUMERIC aus der Umgebung wieder her, obwohl
        # es beim Import (Zeile oben) und in _prepare_environment() auf C stand.
        # libmpv 2.2 parst seine Options-Strings mit locale-abhaengigem strtod
        # und segfaultet bei LC_NUMERIC != C, deshalb hier unmittelbar vor der
        # mpv.MPV()-Konstruktion erneut erzwingen.
        locale.setlocale(locale.LC_NUMERIC, 'C')
        self.mpv = mpv.MPV(
            wid=str(int(self.winId())),
            vo='gpu',
            hwdec='auto-safe',
            keep_open='yes',
            osc=False,
            hr_seek='yes',
            force_seekable='yes',
        )

        @self.mpv.property_observer('time-pos')
        def _time_observer(_name: str, value: float | None) -> None:  # läuft im mpv-Thread!
            if value is not None:
                self.position_changed.emit(float(value))

        @self.mpv.property_observer('duration')
        def _duration_observer(_name: str, value: float | None) -> None:
            if value is not None:
                self.duration_changed.emit(float(value))

        @self.mpv.property_observer('pause')
        def _pause_observer(_name: str, value: bool | None) -> None:
            self.playing_changed.emit(not bool(value))

    # --- Steuerung ---

    @property
    def available(self) -> bool:
        return self.mpv is not None

    def play(self, source: str) -> None:
        if not self.mpv:
            return
        self._current_source = source
        self.mpv.pause = False
        self.mpv.play(source)

    def stop(self) -> None:
        if self.mpv:
            self.mpv.stop()
            self._current_source = None

    def toggle_pause(self) -> None:
        if self.mpv and self._current_source:
            self.mpv.pause = not self.mpv.pause

    def seek(self, seconds: float) -> None:
        if self.mpv and self._current_source:
            try:
                self.mpv.seek(seconds, reference='absolute', precision='exact')
            except SystemError:
                pass  # noch nicht abspielbereit

    def seek_relative(self, delta_s: float) -> None:
        if self.mpv and self._current_source:
            try:
                self.mpv.seek(delta_s, reference='relative', precision='exact')
            except SystemError:
                pass

    def frame_step(self, backwards: bool = False) -> None:
        if self.mpv and self._current_source:
            self.mpv.command('frame-back-step' if backwards else 'frame-step')

    @property
    def position_s(self) -> float:
        if self.mpv and self.mpv.time_pos is not None:
            return float(self.mpv.time_pos)
        return 0.0

    def close_player(self) -> None:
        if self.mpv:
            self.mpv.terminate()
            self.mpv = None
