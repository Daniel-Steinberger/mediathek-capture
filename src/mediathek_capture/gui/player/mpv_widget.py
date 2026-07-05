"""Eingebetteter mpv-Player (python-mpv, wid-Embedding).

Benötigt libmpv (Ubuntu: ``sudo apt install libmpv2``). Fehlt die Bibliothek,
zeigt das Widget einen Hinweis an und die restliche GUI funktioniert normal.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import locale
import logging
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ...storage.paths import data_dir

log = logging.getLogger(__name__)


def _preload_local_libmpv() -> None:
    """Fallback ohne Root-Rechte: lokal entpacktes libmpv laden.

    Ist libmpv nicht systemweit installiert (sudo apt install libmpv2), aber
    unter ~/.local/share/mediathek-capture/libmpv/ abgelegt, wird es per
    RTLD_GLOBAL vorgeladen; der anschließende dlopen per SONAME in python-mpv
    findet dann die bereits geladene Bibliothek. MEDIATHEK_CAPTURE_LIBMPV
    übersteuert das Verzeichnis (gesetzt vom AppImage-AppRun auf usr/lib).
    """
    if ctypes.util.find_library('mpv'):
        return  # systemweit vorhanden

    override = os.environ.get('MEDIATHEK_CAPTURE_LIBMPV')
    libdir = Path(override) if override else data_dir() / 'libmpv'
    candidates = sorted(libdir.glob('libmpv.so.*'))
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
    video_info_changed = Signal(str)  # z.B. '1280x720'
    audio_info_changed = Signal(str)  # z.B. 'aac 48 kHz stereo'
    eof_reached = Signal(bool)
    clicked = Signal()  # Klick ins Video (holt den Tastaturfokus)
    double_clicked = Signal()  # Doppelklick ins Video (Vollbild-Toggle, wie mpv)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setStyleSheet('background-color: black;')
        self.setMinimumSize(320, 180)
        # Klick auf das Video holt den Fokus, damit die Player-Shortcuts greifen
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.mpv: 'mpv.MPV | None' = None
        self._current_source: str | None = None
        self._video_w = 0
        self._video_h = 0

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
            # Timeshift: lokale m3u8 mit absoluten https-Segment-URLs.
            # demuxer-lavf-o ist eine Key-Value-Liste; der Wert MUSS gequotet
            # sein, sonst zerlegen die Kommas ihn in ungültige Einträge
            demuxer_lavf_o='protocol_whitelist="file,http,https,tcp,tls,crypto,data"',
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

        @self.mpv.property_observer('width')
        def _width_observer(_name: str, value: float | None) -> None:
            if value:
                self._video_w = int(value)
                self._emit_video_info()

        @self.mpv.property_observer('height')
        def _height_observer(_name: str, value: float | None) -> None:
            if value:
                self._video_h = int(value)
                self._emit_video_info()

        @self.mpv.property_observer('audio-params')
        def _audio_observer(_name: str, value: Any) -> None:
            self.audio_info_changed.emit(self._format_audio(value))

        @self.mpv.property_observer('eof-reached')
        def _eof_observer(_name: str, value: bool | None) -> None:
            self.eof_reached.emit(bool(value))

        # Mausklicks auf der Videofläche erreichen Qt nicht (das native
        # mpv-Fenster schluckt sie); über mpvs Input-System zurückholen.
        # Die Callbacks laufen im mpv-Thread -> nur Signale emittieren.
        self.mpv.register_key_binding('MBTN_LEFT', self._on_mpv_click)
        self.mpv.register_key_binding('MBTN_LEFT_DBL', self._on_mpv_double_click)

    def _on_mpv_click(
        self, state: str, _name: str | None, _char: str | None, _scale: Any, _arg: Any
    ) -> None:
        if state.startswith('d'):  # nur der Tasten-Druck, nicht das Loslassen
            self.clicked.emit()

    def _on_mpv_double_click(
        self, state: str, _name: str | None, _char: str | None, _scale: Any, _arg: Any
    ) -> None:
        if state.startswith('d'):
            self.double_clicked.emit()

    def _emit_video_info(self) -> None:
        if self._video_w and self._video_h:
            self.video_info_changed.emit(f'{self._video_w}x{self._video_h}')

    @staticmethod
    def _format_audio(value: Any) -> str:
        """Formatiert mpv audio-params (dict oder None) defensiv als Kurztext."""
        if not isinstance(value, dict):
            return ''
        parts: list[str] = []
        fmt = value.get('format')
        if fmt:
            parts.append(str(fmt))
        rate = value.get('samplerate')
        if rate:
            parts.append(f'{rate / 1000:g} kHz')
        channels = value.get('channels')
        if channels:
            parts.append(str(channels))
        return ' '.join(parts)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)

    # --- Steuerung ---

    @property
    def available(self) -> bool:
        return self.mpv is not None

    def play(self, source: str, start_s: float | None = None) -> None:
        if not self.mpv:
            return
        self._current_source = source
        # mpv-Option 'start': Einstiegsposition, bevor die Wiedergabe beginnt
        # (ein seek() direkt nach play() ginge verloren, solange mpv lädt)
        self.mpv.start = f'{start_s:.3f}' if start_s is not None else 'none'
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

    def toggle_mute(self) -> None:
        if self.mpv:
            self.mpv.mute = not self.mpv.mute

    def add_volume(self, delta: int) -> None:
        if self.mpv:
            self.mpv.volume = max(0, min(130, int(self.mpv.volume) + delta))

    def set_audio_language(self, lang: str | None) -> None:
        """Bevorzugte Tonspur-Sprache (mpv alang), wirkt ab der nächsten Wiedergabe."""
        if self.mpv:
            self.mpv.alang = lang or ''

    @property
    def position_s(self) -> float:
        if self.mpv and self.mpv.time_pos is not None:
            return float(self.mpv.time_pos)
        return 0.0

    def close_player(self) -> None:
        if self.mpv:
            self.mpv.terminate()
            self.mpv = None
