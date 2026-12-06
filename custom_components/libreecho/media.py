"""Which Music Assistant player is a voice device, and telling the agent.

Home Assistant's media tools pick a player by name, else by the asking
device's area. In an Echo's area the Echo's own ESPHome media player wins, and
it can't search or play a library, so "play some music" fails unless the
request names the Music Assistant player. Music Assistant also replaces a
player now and then (a new entity and device, often with no area), which breaks
anything set up by hand. So each request is told which Music Assistant player
is the asking device, found afresh every time.
"""

from __future__ import annotations

import re

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

MA = "music_assistant"

MEDIA_LINE = (
    'The speaker you are talking through plays music as the media player "{name}". '
    'When asked to search for, play or control music, audiobooks or other media '
    'without another speaker being named, use player_name "{name}".'
)


def _squash(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").casefold())


def ma_player_for(hass: HomeAssistant, device_id: str | None) -> str | None:
    """The Music Assistant player that is this voice device.

    The same device, else a player whose MA id holds the device's MAC
    (Voice PE), else one whose name matches the device's ignoring spaces and
    case ("bedroom echo" is "bedroomEcho"), else the only one in its area. A
    player that is available beats an unavailable one (an old player Music
    Assistant has replaced) at every step.
    """
    if not device_id:
        return None
    devs = dr.async_get(hass)
    if (device := devs.async_get(device_id)) is None:
        return None
    ents = er.async_get(hass)
    players = [
        e for e in ents.entities.values()
        if e.platform == MA and e.domain == "media_player" and not e.disabled
    ]
    macs = {_squash(v) for k, v in device.connections if k == dr.CONNECTION_NETWORK_MAC}
    names = {_squash(device.name_by_user), _squash(device.name)} - {""}
    same, by_mac, by_name, in_area = [], [], [], []
    for entity in players:
        if entity.device_id == device_id:
            same.append(entity.entity_id)
            continue
        ma_device = devs.async_get(entity.device_id) if entity.device_id else None
        if ma_device is None:
            continue
        ids = {_squash(v) for k, v in ma_device.identifiers if k == MA}
        if macs and any(mac in i for mac in macs for i in ids):
            by_mac.append(entity.entity_id)
        elif names & {_squash(ma_device.name_by_user), _squash(ma_device.name)}:
            by_name.append(entity.entity_id)
        area = entity.area_id or ma_device.area_id
        if device.area_id and area == device.area_id:
            in_area.append(entity.entity_id)

    def available(entity_id: str) -> bool:
        state = hass.states.get(entity_id)
        return state is not None and state.state != STATE_UNAVAILABLE

    for found in (same, by_mac, by_name):
        if live := [e for e in found if available(e)]:
            return live[0]
    live_area = [e for e in in_area if available(e)]
    if len(live_area) == 1:
        return live_area[0]
    for found in (same, by_mac, by_name):
        if found:
            return found[0]
    return in_area[0] if len(in_area) == 1 else None


def media_prompt_line(hass: HomeAssistant, device_id: str | None) -> str:
    """A line naming the asking device's Music Assistant player, or ""."""
    player = ma_player_for(hass, device_id)
    if player is None:
        return ""
    state = hass.states.get(player)
    name = state.name if state is not None else None
    if not name:
        entry = er.async_get(hass).async_get(player)
        name = (entry and (entry.name or entry.original_name)) or player
    return MEDIA_LINE.format(name=name)
