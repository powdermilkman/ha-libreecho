"""Find LibreEcho Echos among the ESPHome devices Home Assistant already has.

The integration never talks to an Echo directly. Each Echo is already
connected through the ESPHome integration, so its room, room EQ switch and
actions are reached through the entities and `esphome.*` actions that
integration created. No Echo password and no Home Assistant token is needed
on either side.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ESPHOME_DOMAIN = "esphome"
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .const import (
    ACTION_ROOM_IDENT,
    ACTION_SET_ROOM_EQ,
    ECHO_MANUFACTURER,
    ROOM_EQ_FILTERS_OBJECT_ID,
    ROOM_EQ_SWITCH_OBJECT_ID,
    REPLY_VOLUME_OBJECT_ID,
    ROOM_OBJECT_ID,
    VOLUME_OBJECT_ID,
)


@dataclass(frozen=True, slots=True)
class Echo:
    """One Echo and the ESPHome entities this integration uses."""

    device_id: str
    name: str
    area_id: str | None
    room_entity_id: str | None
    room_eq_switch_entity_id: str | None
    room_eq_filters_entity_id: str | None
    node_name: str | None
    area_name: str | None = None
    can_identify: bool = False
    volume_entity_id: str | None = None
    reply_volume_entity_id: str | None = None

    @property
    def supports_room_eq(self) -> bool:
        """Whether the firmware offers the room EQ entities."""
        return bool(
            self.room_eq_switch_entity_id
            and self.room_eq_filters_entity_id
            and self.node_name
        )


@callback
def esphome_entry(hass: HomeAssistant, device: dr.DeviceEntry) -> ConfigEntry | None:
    """The ESPHome config entry a device came from, if it is an ESPHome device."""
    # A device has one config entry on current Home Assistant; older versions
    # only had the set.
    entry_id = getattr(device, "config_entry_id", None)
    entry_ids = [entry_id] if entry_id else list(device.config_entries)
    for entry_id in entry_ids:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is not None and entry.domain == ESPHOME_DOMAIN:
            return entry
    return None


@callback
def is_echo(hass: HomeAssistant, device: dr.DeviceEntry) -> bool:
    """Whether a device is a LibreEcho satellite added by ESPHome."""
    if (device.manufacturer or "").lower() != ECHO_MANUFACTURER:
        return False
    return esphome_entry(hass, device) is not None


@callback
def echo_devices(hass: HomeAssistant) -> list[dr.DeviceEntry]:
    """Every Echo device Home Assistant knows."""
    registry = dr.async_get(hass)
    return [
        device
        for entry in hass.config_entries.async_entries(ESPHOME_DOMAIN)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
        if (device.manufacturer or "").lower() == ECHO_MANUFACTURER
    ]


def _object_id(name: str) -> str:
    """ESPHome's object id for an entity name: lower case, anything odd is "_"."""
    return re.sub(r"[^a-z0-9_-]", "_", name.strip().lower())


def matches_object_id(unique_id: str, object_id: str) -> bool:
    """Whether an ESPHome unique id names the Echo entity with this object id.

    Home Assistant has used three shapes, and migrates old ones in place:
    "<mac>/<sub-device>/<type>/<Name>" now, and before that
    "<mac>-<type>-<Name>" and "<mac>-<type>-<object_id>". The Echo's object id
    is always its entity name in lower case with underscores, so all three are
    compared the same way.
    """
    if "/" in unique_id:
        return _object_id(unique_id.rsplit("/", 1)[1]) == object_id
    parts = unique_id.split("-", 2)
    return len(parts) == 3 and _object_id(parts[2]) == object_id


@callback
def _entity_id(
    entities: list[er.RegistryEntry], domain: str, object_id: str
) -> str | None:
    """The ESPHome entity of one domain that is the Echo's <object_id>."""
    for entity in entities:
        if (
            entity.platform == ESPHOME_DOMAIN
            and entity.domain == domain
            and matches_object_id(entity.unique_id, object_id)
        ):
            return entity.entity_id
    return None


@callback
def _node_name(hass: HomeAssistant, device: dr.DeviceEntry) -> str | None:
    """The ESPHome node name, which prefixes the device's esphome.* actions."""
    entry = esphome_entry(hass, device)
    info = getattr(getattr(entry, "runtime_data", None), "device_info", None)
    if info is not None and getattr(info, "name", None):
        return info.name.replace("-", "_")
    return None


@callback
def async_get_echo(hass: HomeAssistant, device_id: str) -> Echo | None:
    """The Echo with this device id, or None."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None or not is_echo(hass, device):
        return None
    entities = er.async_entries_for_device(er.async_get(hass), device_id)
    node = _node_name(hass, device)
    if node and not hass.services.has_service(
        ESPHOME_DOMAIN, f"{node}_{ACTION_SET_ROOM_EQ}"
    ):
        # Older firmware, or ESPHome has not registered the actions yet.
        node = None
    area = ar.async_get(hass).async_get_area(device.area_id) if device.area_id else None
    return Echo(
        device_id=device.id,
        name=device.name_by_user or device.name or device.id,
        area_id=device.area_id,
        room_entity_id=_entity_id(entities, "text", ROOM_OBJECT_ID),
        room_eq_switch_entity_id=_entity_id(
            entities, "switch", ROOM_EQ_SWITCH_OBJECT_ID
        ),
        room_eq_filters_entity_id=_entity_id(
            entities, "sensor", ROOM_EQ_FILTERS_OBJECT_ID
        ),
        node_name=node,
        area_name=area.name if area else None,
        volume_entity_id=_entity_id(entities, "number", VOLUME_OBJECT_ID),
        reply_volume_entity_id=_entity_id(entities, "number", REPLY_VOLUME_OBJECT_ID),
        # Firmware from before the "Which Echo?" chime has no room_ident.
        can_identify=bool(
            node and hass.services.has_service(ESPHOME_DOMAIN, f"{node}_{ACTION_ROOM_IDENT}")
        ),
    )


@callback
def async_get_echoes(hass: HomeAssistant) -> list[Echo]:
    """Every Echo Home Assistant knows, sorted by name."""
    echoes = [
        echo
        for device in echo_devices(hass)
        if (echo := async_get_echo(hass, device.id)) is not None
    ]
    return sorted(echoes, key=lambda echo: echo.name.casefold())
