"""Device adapters: one way to reach any voice device, whatever its hardware.

Plugins and the core never call an Echo's ESPHome actions directly. They ask
for a device's adapter and use its building blocks: speak, play a sound,
glow. Two adapters exist:

- ``EchoAdapter`` for LibreEcho Echos, through their ``esphome.<node>_*``
  actions (announce, play_sound, set_ambient, clear_ambient).
- ``SatelliteAdapter`` for any other Assist satellite (Home Assistant Voice
  PE, ESP32 boxes): ``assist_satellite.announce``, the device's media player,
  and its LED light entity if it has one.

Each adapter says what it can do in ``capabilities``, so a plugin can check
before asking, and anything it can't do raises ``NotSupported``.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .devices import ESPHOME_DOMAIN, _node_name, is_echo
from .pronounce import respeller

_LOGGER = logging.getLogger(__name__)

SPEAK: Final = "speak"
SOUND: Final = "sound"  # a named built-in sound
SOUND_URL: Final = "sound_url"  # any audio URL
GLOW: Final = "glow"
SLEEP_TIMER: Final = "sleep_timer"  # on-device countdown with a smooth fade
WHISPER: Final = "whisper"

GLOW_EFFECTS: Final = ("solid", "breathe")
NAME_RE = re.compile(r"^[a-z0-9_-]{1,15}$")
SOUND_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
COLOUR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
TEXT_MAX = 400


class NotSupported(HomeAssistantError):
    """The device can't do that."""


@dataclass
class DeviceAdapter:
    """A voice device and the building blocks it offers."""

    hass: HomeAssistant
    device_id: str
    name: str
    area_id: str | None
    capabilities: frozenset[str]

    kind = "device"

    @property
    def area_name(self) -> str | None:
        if not self.area_id:
            return None
        area = ar.async_get(self.hass).async_get_area(self.area_id)
        return area.name if area else None

    def can(self, capability: str) -> bool:
        return capability in self.capabilities

    async def async_say(self, text: str) -> None:
        raise NotSupported(f"{self.name} can't speak")

    async def async_play_sound(self, name: str | None = None, url: str | None = None) -> None:
        raise NotSupported(f"{self.name} can't play sounds")

    async def async_glow(
        self, name: str, colour: str, effect: str = "breathe", brightness: int = 60, minutes: int = 0
    ) -> None:
        raise NotSupported(f"{self.name} has no light to glow")

    async def async_clear_glow(self, name: str) -> None:
        raise NotSupported(f"{self.name} has no light to glow")

    def as_json(self) -> dict:
        return {
            "device_id": self.device_id,
            "name": self.name,
            "area_id": self.area_id,
            "area": self.area_name,
            "kind": self.kind,
            "capabilities": sorted(self.capabilities),
        }


def check_glow(name: str, colour: str, effect: str, brightness: int, minutes: int) -> None:
    """The limits the Echo's set_ambient accepts; checked for every device alike."""
    if not NAME_RE.match(name) or name == "all":
        raise HomeAssistantError("A glow name is 1-15 of a-z, 0-9, _ and - (not 'all')")
    if not COLOUR_RE.match(colour):
        raise HomeAssistantError("A glow colour is #RRGGBB")
    if effect not in GLOW_EFFECTS:
        raise HomeAssistantError(f"A glow effect is one of {', '.join(GLOW_EFFECTS)}")
    if not 1 <= brightness <= 100 or not 0 <= minutes <= 1440:
        raise HomeAssistantError("Brightness is 1-100 and minutes 0-1440")


def announces(hass: HomeAssistant, satellite: str) -> bool:
    """True when an Assist satellite can speak announcements in its pipeline's voice."""
    state = hass.states.get(satellite)
    if state is None or state.state == "unavailable":
        return False
    features = state.attributes.get("supported_features") or 0
    return bool(features & 1) and hass.services.has_service("assist_satellite", "announce")


@dataclass
class EchoAdapter(DeviceAdapter):
    """A LibreEcho Echo, through its ESPHome actions."""

    node: str | None = None
    media_player: str | None = None
    satellite: str | None = None

    kind = "libreecho"

    def _action(self, action: str) -> str:
        if not self.node or not self.hass.services.has_service(ESPHOME_DOMAIN, f"{self.node}_{action}"):
            raise NotSupported(f"{self.name}'s firmware has no {action}")
        return f"{self.node}_{action}"

    async def async_say(self, text: str) -> None:
        # In the assistant's own voice: an announcement through the Echo's
        # Assist satellite is spoken by its pipeline's text-to-speech, the
        # same voice as its replies.
        if self.satellite and announces(self.hass, self.satellite):
            text = " ".join(text.split())[:TEXT_MAX]
            if text:
                await self.hass.services.async_call(
                    "assist_satellite",
                    "announce",
                    {"entity_id": self.satellite, "message": text, "preannounce": False},
                    blocking=True,
                )
            return
        # Older firmware: the Echo speaks with its own built-in voice, not
        # Home Assistant's, so names are respelled here (pronounce.py).
        text = " ".join(respeller(self.hass).respell(text).split())[:TEXT_MAX]
        if not text:
            return
        await self.hass.services.async_call(
            ESPHOME_DOMAIN, self._action("announce"), {"text": text}, blocking=True
        )

    async def async_play_sound(self, name: str | None = None, url: str | None = None) -> None:
        if name is not None:
            if not SOUND_RE.match(name):
                raise HomeAssistantError("A sound name is a-z, 0-9, _ and -")
            await self.hass.services.async_call(
                ESPHOME_DOMAIN, self._action("play_sound"), {"name": name}, blocking=True
            )
            return
        await _play_url(self.hass, self.media_player, url, self.name)

    async def async_glow(
        self, name: str, colour: str, effect: str = "breathe", brightness: int = 60, minutes: int = 0
    ) -> None:
        check_glow(name, colour, effect, brightness, minutes)
        await self.hass.services.async_call(
            ESPHOME_DOMAIN,
            self._action("set_ambient"),
            {
                "name": name,
                "colour": colour.upper(),
                "effect": effect.capitalize(),
                "brightness": brightness,
                "minutes": minutes,
            },
            blocking=True,
        )

    async def async_clear_glow(self, name: str) -> None:
        if name != "all" and not NAME_RE.match(name):
            raise HomeAssistantError("A glow name is 1-15 of a-z, 0-9, _ and -")
        await self.hass.services.async_call(
            ESPHOME_DOMAIN, self._action("clear_ambient"), {"name": name}, blocking=True
        )


@dataclass
class SatelliteAdapter(DeviceAdapter):
    """Any other Assist satellite, through standard Home Assistant entities."""

    satellite: str | None = None
    media_player: str | None = None
    light: str | None = None

    kind = "assist_satellite"

    async def async_say(self, text: str) -> None:
        text = " ".join(text.split())[:TEXT_MAX]
        if not text:
            return
        if self.satellite is None:
            raise NotSupported(f"{self.name} can't speak")
        await self.hass.services.async_call(
            "assist_satellite",
            "announce",
            {"entity_id": self.satellite, "message": text, "preannounce": False},
            blocking=True,
        )

    async def async_play_sound(self, name: str | None = None, url: str | None = None) -> None:
        if name is not None:
            raise NotSupported(f"{self.name} has no built-in sounds; give a URL")
        await _play_url(self.hass, self.media_player, url, self.name)

    async def async_glow(
        self, name: str, colour: str, effect: str = "breathe", brightness: int = 60, minutes: int = 0
    ) -> None:
        check_glow(name, colour, effect, brightness, minutes)
        if self.light is None:
            raise NotSupported(f"{self.name} has no light to glow")
        data = {
            "entity_id": self.light,
            "rgb_color": [int(colour[i : i + 2], 16) for i in (1, 3, 5)],
            "brightness_pct": brightness,
        }
        state = self.hass.states.get(self.light)
        effects = (state.attributes.get("effect_list") or []) if state else []
        wanted = next((e for e in effects if e.casefold() in ("pulse", "breathe", "slow pulse")), None)
        if effect == "breathe" and wanted:
            data["effect"] = wanted
        await self.hass.services.async_call("light", "turn_on", data, blocking=True)

    async def async_clear_glow(self, name: str) -> None:
        if self.light is None:
            raise NotSupported(f"{self.name} has no light to glow")
        await self.hass.services.async_call(
            "light", "turn_off", {"entity_id": self.light}, blocking=True
        )


async def _play_url(hass: HomeAssistant, player: str | None, url: str | None, name: str) -> None:
    if not url:
        raise HomeAssistantError("Give a sound name or a URL")
    if player is None:
        raise NotSupported(f"{name} has no media player")
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": player,
            "media_content_id": url,
            "media_content_type": "music",
            "announce": True,
        },
        blocking=True,
    )


def _first(entities: list[er.RegistryEntry], domain: str) -> str | None:
    for entity in entities:
        if entity.domain == domain and not entity.disabled:
            return entity.entity_id
    return None


@callback
def async_get_adapter(hass: HomeAssistant, device_id: str | None) -> DeviceAdapter | None:
    """The adapter for a device, or None if it is not a voice device."""
    if not device_id:
        return None
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return None
    entities = er.async_entries_for_device(er.async_get(hass), device_id)
    satellite = _first(entities, "assist_satellite")
    player = _first(entities, "media_player")
    name = device.name_by_user or device.name or device_id
    if is_echo(hass, device):
        node = _node_name(hass, device)
        caps = {SOUND_URL} if player else set()
        for action, cap in (
            ("announce", SPEAK),
            ("play_sound", SOUND),
            ("set_ambient", GLOW),
            ("sleep_timer", SLEEP_TIMER),
        ):
            if node and hass.services.has_service(ESPHOME_DOMAIN, f"{node}_{action}"):
                caps.add(cap)
        if satellite and announces(hass, satellite):
            caps.add(SPEAK)
        if any(e.domain == "switch" and e.unique_id.lower().endswith("whisper_replies") for e in entities):
            caps.add(WHISPER)
        return EchoAdapter(
            hass, device_id, name, device.area_id, frozenset(caps),
            node=node, media_player=player, satellite=satellite,
        )
    if satellite is None:
        return None
    light = _first(entities, "light")
    caps = {SPEAK}
    if player:
        caps.add(SOUND_URL)
    if light:
        caps.add(GLOW)
    return SatelliteAdapter(
        hass, device_id, name, device.area_id, frozenset(caps),
        satellite=satellite, media_player=player, light=light,
    )


@callback
def async_get_voice_devices(hass: HomeAssistant) -> list[DeviceAdapter]:
    """Every Echo and Assist satellite, sorted by name."""
    registry = er.async_get(hass)
    device_ids = {
        entity.device_id
        for entity in registry.entities.values()
        if entity.domain == "assist_satellite" and entity.device_id
    }
    from .devices import echo_devices  # noqa: PLC0415

    device_ids.update(device.id for device in echo_devices(hass))
    adapters = [a for d in device_ids if (a := async_get_adapter(hass, d)) is not None]
    return sorted(adapters, key=lambda a: a.name.casefold())


@callback
def async_resolve(
    hass: HomeAssistant,
    *,
    device_ids: list[str] | None = None,
    area_ids: list[str] | None = None,
    nearest_person_id: str | None = None,
) -> list[DeviceAdapter]:
    """The voice devices a target names: devices, areas, or a person's nearest.

    With nothing named, every voice device.
    """
    if nearest_person_id is not None:
        people = hass.data.get("libreecho", {}).get("people")
        device_id = people.nearest_device(nearest_person_id) if people else None
        adapter = async_get_adapter(hass, device_id)
        if adapter is None:
            raise HomeAssistantError("I don't know where that person is yet")
        return [adapter]
    everything = async_get_voice_devices(hass)
    if not device_ids and not area_ids:
        return everything
    chosen = [
        a for a in everything
        if a.device_id in (device_ids or []) or (a.area_id and a.area_id in (area_ids or []))
    ]
    return chosen
