"""Plugins that ship with LibreEcho. They use the same plugin API as any other."""

from __future__ import annotations

from .audiobooks import AudiobooksPlugin
from .browser import BrowserPlugin
from .calendar import CalendarPlugin
from .cameras import CamerasPlugin
from .expert import ExpertPlugin
from .memory import MemoryPlugin


def builtin_plugins() -> list:
    return [AudiobooksPlugin(), BrowserPlugin(), CalendarPlugin(), CamerasPlugin(), ExpertPlugin(), MemoryPlugin()]
