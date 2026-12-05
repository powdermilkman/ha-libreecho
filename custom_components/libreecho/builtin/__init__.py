"""Plugins that ship with LibreEcho. They use the same plugin API as any other."""

from __future__ import annotations

from .audiobooks import AudiobooksPlugin
from .calendar import CalendarPlugin


def builtin_plugins() -> list:
    return [AudiobooksPlugin(), CalendarPlugin()]
