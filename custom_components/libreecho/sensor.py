"""Sensors of the People layer.

A "Speaker" sensor on each Echo: who voice ID heard last.

The state is the person's name, "Guest", or "Unknown" for a voice nobody has
named yet; it is empty until the Echo's first command with voice ID on. Use
it in automations or templates, or the libreecho_speaker event for each
command as it happens.

A "Last heard" sensor for each household member: the room (area, else the
device's name) they last spoke in, with the device and time as attributes.
It works for any Assist satellite, not only Echos.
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
from .people import _area_name
from .people import SIGNAL_LAST_HEARD, SIGNAL_PEOPLE, People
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

    people: People = hass.data[DOMAIN]["people"]
    with_sensor: set[str] = set()

    @callback
    def add_people() -> None:
        new = [p for p in people.household() if p.id not in with_sensor]
        with_sensor.update(p.id for p in new)
        if new:
            async_add_entities([LastHeardSensor(entry, p.id) for p in new])

    add_people()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_PEOPLE, add_people))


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
            "confidence": self._speaker.confidence.get(self._device_id),
            "heard_at": result.when if result else None,
        }


class LastHeardSensor(SensorEntity):
    """Where a household member last spoke to a voice assistant."""

    _attr_should_poll = False
    _attr_icon = "mdi:account-voice"

    def __init__(self, entry: ConfigEntry, person_id: str) -> None:
        self._person_id = person_id
        self._attr_unique_id = f"{entry.entry_id}-{person_id}-last_heard"

    @property
    def _people(self) -> People:
        return self.hass.data[DOMAIN]["people"]

    @property
    def name(self) -> str:
        person = self._people.person(self._person_id)
        return f"{person.name if person else 'Someone'} last heard"

    @property
    def available(self) -> bool:
        person = self._people.person(self._person_id)
        return person is not None and not person.guest

    async def async_added_to_hass(self) -> None:
        for signal in (SIGNAL_LAST_HEARD.format(self._person_id), SIGNAL_PEOPLE):
            self.async_on_remove(
                async_dispatcher_connect(self.hass, signal, self.async_write_ha_state)
            )

    @property
    def native_value(self) -> str | None:
        heard = self._people.last_heard.get(self._person_id)
        if heard is None:
            return None
        area = _area_name(self.hass, heard.get("area_id"))
        return area or heard.get("device_name")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        heard = self._people.last_heard.get(self._person_id) or {}
        person = self._people.person(self._person_id)
        return {
            "person_entity_id": person.person_entity_id if person else None,
            "device_id": heard.get("device_id"),
            "device_name": heard.get("device_name"),
            "area_id": heard.get("area_id"),
            "heard_at": heard.get("when"),
            "confidence": heard.get("confidence"),
        }
