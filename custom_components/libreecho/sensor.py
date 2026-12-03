"""A "Speaker" sensor on each Echo: who voice ID heard last.

The state is the person's name, "Guest", or "Unknown" for a voice nobody has
named yet; it is empty until the Echo's first command with voice ID on. Use
it in automations or templates, or the libreecho_speaker event for each
command as it happens.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .devices import async_get_echoes, is_echo
from .speaker.manager import SIGNAL_SPEAKER, SpeakerID

UNKNOWN = "Unknown"
GUEST = "Guest"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One sensor per Echo, including Echos added later."""
    added: set[str] = set()

    @callback
    def add(device_ids: list[str]) -> None:
        new = [d for d in device_ids if d not in added]
        added.update(new)
        registry = dr.async_get(hass)
        entities = []
        for device_id in new:
            if (device := registry.async_get(device_id)) is not None:
                entities.append(SpeakerSensor(entry, device))
        if entities:
            async_add_entities(entities)

    add([echo.device_id for echo in async_get_echoes(hass)])

    @callback
    def device_changed(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["action"] == "remove":
            return
        device = dr.async_get(hass).async_get(event.data["device_id"])
        if device is not None and is_echo(hass, device):
            add([device.id])

    entry.async_on_unload(
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, device_changed)
    )


class SpeakerSensor(SensorEntity):
    """Who the Echo heard last."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "speaker"
    _attr_icon = "mdi:account-voice"

    def __init__(self, entry: ConfigEntry, device: dr.DeviceEntry) -> None:
        self._device_id = device.id
        self._attr_unique_id = f"{device.id}-speaker"
        # The Echo's device belongs to the ESPHome integration, and a device
        # has one owner, so this sensor is attached to it rather than claiming it.
        self.device_entry = device

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_SPEAKER.format(self._device_id),
                self.async_write_ha_state,
            )
        )

    @property
    def _speaker(self) -> SpeakerID:
        return self.hass.data[DOMAIN]["speaker"]

    @property
    def native_value(self) -> str | None:
        result = self._speaker.last.get(self._device_id)
        if result is None or not result.heard:
            return None
        if result.person is None:
            return UNKNOWN
        return GUEST if result.person.guest else result.person.name

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        result = self._speaker.last.get(self._device_id)
        person = result.person if result else None
        return {
            "recognised": bool(result and result.recognised),
            "person_entity_id": person.person_entity_id if person else None,
            "score": result.score if result else None,
            "heard_at": result.when if result else None,
        }
