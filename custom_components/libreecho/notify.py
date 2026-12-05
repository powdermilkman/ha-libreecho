"""notify.libreecho: send a notification to the household inbox.

``notify.send_message`` with this entity adds a general notification: the
rings glow and a short Action press (or "read my notifications") reads it.
For a person, a reminder, or particular devices use ``libreecho.notify``.
"""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([InboxNotify(entry)])


class InboxNotify(NotifyEntity):
    """The household inbox."""

    _attr_name = "LibreEcho"
    _attr_icon = "mdi:inbox-arrow-down"

    def __init__(self, entry: ConfigEntry) -> None:
        self._attr_unique_id = f"{entry.entry_id}-inbox"

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        self.hass.data[DOMAIN]["inbox"].notify(message, title=title)
