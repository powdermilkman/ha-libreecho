"""LibreEcho companion integration.

Adds what the ESPHome connection alone cannot: keeps each Echo's room and its
Home Assistant area in step, asks in Repairs when an Echo has no room, serves
the phone-microphone Room EQ page over Home Assistant's own address, and moves
Music Assistant playback after the people who ask it to follow them.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .music_follow import MusicFollow
from .room_eq import async_setup_room_eq, async_unload_room_eq
from .room_sync import RoomSync

PLATFORMS = [Platform.SWITCH]

type LibreEchoConfigEntry = ConfigEntry[RoomSync]


async def async_setup_entry(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> bool:
    """Start the room sync and music follow, and add the Room EQ page."""
    sync = RoomSync(hass)
    sync.async_start()
    entry.runtime_data = sync
    follow = MusicFollow(hass, entry)
    hass.data.setdefault(DOMAIN, {})["music_follow"] = follow
    follow.async_start()
    entry.async_on_unload(entry.add_update_listener(_entry_changed))
    await async_setup_room_eq(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _entry_changed(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> None:
    """A person was added, changed or removed: start again with the new list."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> bool:
    """Stop the sync and music follow, and remove the page."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    entry.runtime_data.async_stop()
    hass.data[DOMAIN].pop("music_follow").async_stop()
    async_unload_room_eq(hass)
    return True
