""""Music follows <name>" switches, one per Music follow sub-entry, and a
"Music visuals off for audiobooks" switch on each Echo."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN, SUBENTRY_MUSIC_FOLLOW
from .devices import echo_devices, is_echo
from .music_follow import MusicFollow
from .spoken_audio import SpokenAudio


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

    spoken: SpokenAudio = hass.data[DOMAIN]["spoken_audio"]
    added: set[str] = set()

    @callback
    def add(devices: list[dr.DeviceEntry]) -> None:
        new = [SpokenAudioSwitch(spoken, d) for d in devices if d.id not in added]
        added.update(d.id for d in devices)
        if new:
            async_add_entities(new)

    add(echo_devices(hass))

    @callback
    def device_changed(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["action"] == "remove":
            return
        device = dr.async_get(hass).async_get(event.data["device_id"])
        if device is not None and is_echo(hass, device):
            add([device])

    entry.async_on_unload(hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, device_changed))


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


class SpokenAudioSwitch(RestoreEntity, SwitchEntity):
    """Whether this Echo's ring skips its music visuals for audiobooks. On until turned off."""

    _attr_has_entity_name = True
    _attr_translation_key = "audiobook_visuals_off"
    _attr_icon = "mdi:book-music"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, spoken: SpokenAudio, device: dr.DeviceEntry) -> None:
        self._spoken = spoken
        self._device_id = device.id
        self._attr_unique_id = f"{device.id}-audiobook_visuals_off"
        # The device belongs to ESPHome: attach, don't claim.
        self.device_entry = device
        self._attr_is_on = True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        self._set(last is None or last.state == STATE_ON)

    def _set(self, on: bool) -> None:
        self._attr_is_on = on
        self._spoken.async_set_enabled(self._device_id, on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._set(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._set(False)
        self.async_write_ha_state()
