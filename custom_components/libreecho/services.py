"""LibreEcho's building blocks as Home Assistant actions.

The same things plugins can do, for automations and scripts: say something,
play a sound, glow and clear a glow, set or cancel a sleep timer, on Echos and other Assist satellites.

Targets: ``device_id`` and ``area_id`` (one or a list), or ``person`` (a
person entity or a name): the device that person was last heard on. With no
target, every voice device. Do not disturb is respected for anything but
clearing a glow.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv

from .adapters import COLOUR_RE, GLOW_EFFECTS, NAME_RE, DeviceAdapter, async_resolve
from .const import DOMAIN

SERVICE_SAY = "say"
SERVICE_PLAY_SOUND = "play_sound"
SERVICE_GLOW = "glow"
SERVICE_CLEAR_GLOW = "clear_glow"
SERVICE_SLEEP_TIMER = "sleep_timer"
SERVICE_CANCEL_SLEEP_TIMER = "cancel_sleep_timer"
SERVICES = (
    SERVICE_SAY,
    SERVICE_PLAY_SOUND,
    SERVICE_GLOW,
    SERVICE_CLEAR_GLOW,
    SERVICE_SLEEP_TIMER,
    SERVICE_CANCEL_SLEEP_TIMER,
)

TARGET = {
    vol.Optional("device_id"): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional("area_id"): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional("person"): cv.string,
}
SAY_SCHEMA = vol.Schema({**TARGET, vol.Required("message"): vol.All(cv.string, vol.Length(min=1, max=400))})
SOUND_SCHEMA = vol.Schema(
    {**TARGET, vol.Exclusive("name", "sound"): cv.string, vol.Exclusive("url", "sound"): cv.url}
)
GLOW_SCHEMA = vol.Schema(
    {
        **TARGET,
        vol.Optional("name", default="glow"): vol.All(cv.string, vol.Match(NAME_RE), vol.NotIn(["all"])),
        vol.Optional("colour", default="#FFB000"): vol.All(cv.string, vol.Match(COLOUR_RE)),
        vol.Optional("effect", default="breathe"): vol.In(GLOW_EFFECTS),
        vol.Optional("brightness", default=60): vol.All(vol.Coerce(int), vol.Range(1, 100)),
        vol.Optional("minutes", default=0): vol.All(vol.Coerce(int), vol.Range(0, 1440)),
    }
)
CLEAR_SCHEMA = vol.Schema({**TARGET, vol.Optional("name", default="glow"): cv.string})
SLEEP_SCHEMA = vol.Schema(
    {
        **TARGET,
        vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(1, 720)),
        vol.Optional("fade_seconds", default=120): vol.All(vol.Coerce(int), vol.Range(0, 600)),
    }
)
CANCEL_SLEEP_SCHEMA = vol.Schema(TARGET)


def _targets(hass: HomeAssistant, data: dict[str, Any]) -> list[DeviceAdapter]:
    person_id = None
    if who := data.get("person"):
        people = hass.data[DOMAIN]["people"]
        person = next(
            (p for p in people.people.values() if p.person_entity_id == who), None
        ) or people.find(who)
        if person is None:
            raise ServiceValidationError(f"LibreEcho doesn't know {who}")
        person_id = person.id
    try:
        return async_resolve(
            hass,
            device_ids=data.get("device_id"),
            area_ids=data.get("area_id"),
            nearest_person_id=person_id,
        )
    except Exception as err:
        raise ServiceValidationError(str(err)) from err


def _api(hass: HomeAssistant):
    from .plugins.api import LibreEchoAPI  # noqa: PLC0415

    return LibreEchoAPI(hass, hass.data[DOMAIN]["plugins"], "automation")


def async_setup_services(hass: HomeAssistant) -> None:
    async def say(call: ServiceCall) -> ServiceResponse:
        done = await _api(hass).async_say(call.data["message"], _targets(hass, call.data))
        return {"device_ids": done}

    async def play_sound(call: ServiceCall) -> ServiceResponse:
        if "name" not in call.data and "url" not in call.data:
            raise ServiceValidationError("Give a sound name or a URL")
        done = await _api(hass).async_play_sound(
            _targets(hass, call.data), name=call.data.get("name"), url=call.data.get("url")
        )
        return {"device_ids": done}

    async def glow(call: ServiceCall) -> ServiceResponse:
        d = call.data
        done = await _api(hass).async_glow(
            _targets(hass, d), d["name"], d["colour"], d["effect"], d["brightness"], d["minutes"]
        )
        return {"device_ids": done}

    async def clear_glow(call: ServiceCall) -> ServiceResponse:
        done = await _api(hass).async_clear_glow(_targets(hass, call.data), call.data["name"])
        return {"device_ids": done}

    async def sleep_timer(call: ServiceCall) -> ServiceResponse:
        d = call.data
        done = await _api(hass).async_sleep_timer(_targets(hass, d), d["minutes"], d["fade_seconds"])
        return {"device_ids": done}

    async def cancel_sleep_timer(call: ServiceCall) -> ServiceResponse:
        done = await _api(hass).async_cancel_sleep_timer(_targets(hass, call.data))
        return {"device_ids": done}

    for name, handler, schema in (
        (SERVICE_SAY, say, SAY_SCHEMA),
        (SERVICE_PLAY_SOUND, play_sound, SOUND_SCHEMA),
        (SERVICE_GLOW, glow, GLOW_SCHEMA),
        (SERVICE_CLEAR_GLOW, clear_glow, CLEAR_SCHEMA),
        (SERVICE_SLEEP_TIMER, sleep_timer, SLEEP_SCHEMA),
        (SERVICE_CANCEL_SLEEP_TIMER, cancel_sleep_timer, CANCEL_SLEEP_SCHEMA),
    ):
        hass.services.async_register(
            DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.OPTIONAL
        )


def async_unload_services(hass: HomeAssistant) -> None:
    for name in SERVICES:
        hass.services.async_remove(DOMAIN, name)
