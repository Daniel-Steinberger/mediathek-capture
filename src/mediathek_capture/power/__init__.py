"""Energieverwaltung: Suspend verhindern bzw. rechtzeitig aufwachen.

Kernlogik ohne Qt-Abhängigkeit (dbus-fast + Subprozesse), siehe
plans/2026-07-04-energieverwaltung.md.
"""

from .manager import PowerManager, PowerStatus, create_power_manager

__all__ = ['PowerManager', 'PowerStatus', 'create_power_manager']
