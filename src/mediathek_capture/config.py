"""Anwendungskonfiguration (TOML unter ~/.config/mediathek-capture/config.toml)."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .storage.paths import atomic_write_text, config_dir, default_recordings_dir


class AppConfig(BaseModel):
    recordings_dir: str = str(default_recordings_dir())
    # Sicherheitspuffer für Timer-Aufnahmen
    pre_pad_s: int = 120
    post_pad_s: int = 600
    # Netzwerk
    connect_timeout_s: float = 5.0
    read_timeout_s: float = 10.0
    downloads_per_host: int = 6
    # Probing
    probe_max_lookback_s: int = 12 * 3600
    probe_concurrency: int = 4
    probe_window_k: int = 3
    # Timeshift-Vorschau: Abstand zur Live-Kante (frische Segmente können 404 sein)
    timeshift_hold_back_segments: int = 3
    # Timeshift-Cache: beim Schauen Segmente lokal speichern (spätere
    # Aufnahmen über denselben Zeitraum laden sie nicht erneut)
    timeshift_cache: bool = False
    # Zoom-Ausschnitt: zweite, feiner skalierte Zeitleiste im Player
    timeshift_zoom: bool = False
    # EPG
    epg_ttl_s: int = 6 * 3600
    # NTP
    ntp_server: str = 'pool.ntp.org'
    ntp_warn_offset_s: float = 2.0
    # Energieverwaltung (siehe plans/2026-07-04-energieverwaltung.md)
    power_mode: Literal['inhibit', 'sleep_wake', 'off'] = 'inhibit'
    power_wake_lead_s: int = 180
    power_inhibit_lid: bool = False
    power_xfce_compat: Literal['auto', 'on', 'off'] = 'auto'
    power_wake_command: str = 'sudo -n /usr/sbin/rtcwake -m no -t {epoch}'

    @property
    def recordings_path(self) -> Path:
        return Path(self.recordings_dir).expanduser()


def config_path() -> Path:
    return config_dir() / 'config.toml'


def load_config() -> AppConfig:
    path = config_path()
    if path.exists():
        with path.open('rb') as f:
            return AppConfig(**tomllib.load(f))
    return AppConfig()


def save_config(cfg: AppConfig) -> None:
    lines = []
    for key, value in cfg.model_dump().items():
        if isinstance(value, str):
            escaped = value.replace('\\', '\\\\').replace('"', '\\"')
            lines.append(f'{key} = "{escaped}"')
        elif isinstance(value, bool):
            lines.append(f'{key} = {str(value).lower()}')
        else:
            lines.append(f'{key} = {value}')
    atomic_write_text(config_path(), '\n'.join(lines) + '\n')
