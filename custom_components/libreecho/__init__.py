"""LibreEcho companion integration.

Adds what the ESPHome connection alone cannot: keeps each Echo's room and its
Home Assistant area in step, asks in Repairs when an Echo has no room, and
serves the phone-microphone Room EQ page over Home Assistant's own address.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .room_eq import async_setup_room_eq, async_unload_room_eq
from .room_sync import RoomSync

type LibreEchoConfigEntry = ConfigEntry[RoomSync]


async def async_setup_entry(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> bool:
    """Start the room sync and add the Room EQ page."""
    sync = RoomSync(hass)
    sync.async_start()
    entry.runtime_data = sync
    await async_setup_room_eq(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> bool:
    """Stop the sync and remove the page."""
    entry.runtime_data.async_stop()
    async_unload_room_eq(hass)
    return True
