"""Verzeichnislayout und Pfad-Helfer."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import platformdirs

APP_NAME = 'mediathek-capture'


def config_dir() -> Path:
    return Path(platformdirs.user_config_dir(APP_NAME))


def cache_dir() -> Path:
    return Path(platformdirs.user_cache_dir(APP_NAME))


def data_dir() -> Path:
    return Path(platformdirs.user_data_dir(APP_NAME))


def log_dir() -> Path:
    return Path(platformdirs.user_log_dir(APP_NAME))


def default_recordings_dir() -> Path:
    videos = Path(os.environ.get('XDG_VIDEOS_DIR', Path.home() / 'Videos'))
    return videos / APP_NAME


def free_space_bytes(path: Path) -> int:
    p = path
    while not p.exists():
        p = p.parent
    return shutil.disk_usage(p).free


def atomic_write_text(path: Path, text: str) -> None:
    """Crash-sicheres Schreiben: erst .tmp, dann rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(text, encoding='utf-8')
    tmp.replace(path)
