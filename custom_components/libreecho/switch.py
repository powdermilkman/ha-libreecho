""""Music follows <name>" switches, one per Music follow sub-entry, and a
"Music visuals off for audiobooks" switch on each Echo and a "Pause audiobooks
while listening" switch on each voice device, and a "Wake word updates" switch
on each Echo while a wake word trainer is set."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .adapters import EchoAdapter, async_get_adapter, async_get_voice_devices
from .const import DOMAIN, SUBENTRY_MUSIC_FOLLOW
from .music_follow import MusicFollow
from .spoken_audio import SpokenAudio
from .wake_trainer import WakeTrainer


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
    trainer: WakeTrainer | None = hass.data[DOMAIN].get("wake_trainer")
    added: set[str] = set()

    @callback
    def add(adapters) -> None:
        registry = dr.async_get(hass)
        new: list[SwitchEntity] = []
        for adapter in adapters:
            if adapter.device_id in added or (device := registry.async_get(adapter.device_id)) is None:
                continue
            added.add(adapter.device_id)
            new.append(PauseBooksSwitch(spoken, device))
            if isinstance(adapter, EchoAdapter):
                new.append(SpokenAudioSwitch(spoken, device))
                if trainer is not None:
                    new.append(WakeWordUpdatesSwitch(trainer, device))
        if new:
            async_add_entities(new)

    add(async_get_voice_devices(hass))

    @callback
    def device_changed(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["action"] == "remove":
            return
        if (adapter := async_get_adapter(hass, event.data["device_id"])) is not None:
            add([adapter])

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


class PauseBooksSwitch(SpokenAudioSwitch):
    """Whether an audiobook or podcast pauses while this device listens. On until turned off."""

    _attr_translation_key = "pause_books_listening"
    _attr_icon = "mdi:book-clock"

    def __init__(self, spoken: SpokenAudio, device: dr.DeviceEntry) -> None:
        super().__init__(spoken, device)
        self._attr_unique_id = f"{device.id}-pause_books_listening"

    def _set(self, on: bool) -> None:
        self._attr_is_on = on
        self._spoken.async_set_pause_enabled(self._device_id, on)


class WakeWordUpdatesSwitch(RestoreEntity, SwitchEntity):
    """Whether new versions from the wake word trainer are installed on this Echo. On until turned off."""

    _attr_has_entity_name = True
    _attr_translation_key = "wake_word_updates"
    _attr_icon = "mdi:account-voice"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, trainer: WakeTrainer, device: dr.DeviceEntry) -> None:
        self._trainer = trainer
        self._device_id = device.id
        self._attr_unique_id = f"{device.id}-wake_word_updates"
        self.device_entry = device
        self._attr_is_on = True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        self._set(last is None or last.state == STATE_ON)

    def _set(self, on: bool) -> None:
        self._attr_is_on = on
        self._trainer.async_set_enabled(self._device_id, on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._set(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._set(False)
        self.async_write_ha_state()
