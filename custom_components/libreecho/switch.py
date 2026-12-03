""""Music follows <name>" switches, one per Music follow sub-entry."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN, SUBENTRY_MUSIC_FOLLOW
from .music_follow import MusicFollow


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    follow: MusicFollow = hass.data[DOMAIN]["music_follow"]
    for sub in entry.subentries.values():
        if sub.subentry_type == SUBENTRY_MUSIC_FOLLOW:
            async_add_entities(
                [MusicFollowSwitch(follow, sub.subentry_id, sub.title)],
                config_subentry_id=sub.subentry_id,
            )


class MusicFollowSwitch(RestoreEntity, SwitchEntity):
    """Whether music follows this person. Off until turned on."""

    _attr_icon = "mdi:music-note-plus"

    def __init__(self, follow: MusicFollow, subentry_id: str, name: str) -> None:
        self._follow = follow
        self._subentry_id = subentry_id
        self._attr_name = f"Music follows {name}"
        self._attr_unique_id = f"{subentry_id}-music-follow"
        self._attr_is_on = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        self._set(last is not None and last.state == STATE_ON)

    def _set(self, on: bool) -> None:
        self._attr_is_on = on
        self._follow.async_set_enabled(self._subentry_id, on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._set(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._set(False)
        self.async_write_ha_state()
