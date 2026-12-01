"""Matching Echo rooms to Home Assistant areas."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar

from .const import ROOM_MAX_BYTES


def echo_room_name(name: str) -> str:
    """An area name as the Echo can store it.

    The Echo keeps at most 48 bytes on one line, without quotes or
    backslashes. Anything else is dropped and long names are cut on a
    character boundary.
    """
    cleaned = "".join(
        " " if ch in "\r\n\t" else ch
        for ch in name
        if ch not in '"\\' and (ch in "\r\n\t" or (ord(ch) >= 0x20 and ord(ch) != 0x7F))
    )
    cleaned = " ".join(cleaned.split())
    encoded = cleaned.encode()
    if len(encoded) <= ROOM_MAX_BYTES:
        return cleaned
    return encoded[:ROOM_MAX_BYTES].decode(errors="ignore").rstrip()


@callback
def find_area(hass: HomeAssistant, room: str) -> ar.AreaEntry | None:
    """The area an Echo room names: by name, then alias, then shortened name."""
    registry = ar.async_get(hass)
    if area := registry.async_get_area_by_name(room):
        return area
    if areas := registry.async_get_areas_by_alias(room):
        return areas[0]
    folded = room.casefold()
    for area in registry.async_list_areas():
        if echo_room_name(area.name).casefold() == folded:
            return area
    return None
