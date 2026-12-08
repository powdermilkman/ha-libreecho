"""Alarm actions (libreecho.set_alarm, ...) and the Alarms tab's websocket commands."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .adapters import async_get_voice_devices
from .alarm_intents import parse_time
from .alarms import (
    DAY_NAMES,
    DEFAULT_PROMPT,
    LABEL_MAX,
    LIGHTS,
    MEDIA_MAX,
    PROMPT_MAX,
    SOUNDS,
    Alarms,
)
from .const import DOMAIN

SERVICE_SET_ALARM = "set_alarm"
SERVICE_CANCEL_ALARM = "cancel_alarm"
SERVICE_SKIP_ALARM = "skip_alarm"
SERVICE_SNOOZE_ALARM = "snooze_alarm"
SERVICE_STOP_ALARM = "stop_alarm"
ALARM_SERVICES = (
    SERVICE_SET_ALARM, SERVICE_CANCEL_ALARM, SERVICE_SKIP_ALARM, SERVICE_SNOOZE_ALARM, SERVICE_STOP_ALARM,
)

DAYS = vol.All(cv.ensure_list, [vol.In(DAY_NAMES)])
SET_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Exclusive("time", "when"): cv.string,
        vol.Exclusive("at", "when"): cv.datetime,
        vol.Optional("days", default=[]): DAYS,
        vol.Optional("label", default=""): vol.All(cv.string, vol.Length(max=LABEL_MAX)),
        vol.Optional("sound", default="auto"): vol.In(SOUNDS),
        vol.Optional("media", default=""): vol.All(cv.string, vol.Length(max=MEDIA_MAX)),
        vol.Optional("person"): cv.string,
        vol.Optional("lights", default="off"): vol.In(LIGHTS),
        vol.Optional("make_sure_up", default=False): cv.boolean,
        vol.Optional("briefing"): cv.boolean,
        vol.Optional("skip_days_off", default=False): cv.boolean,
    }
)
TAG_SCHEMA = vol.Schema({vol.Required("tag"): cv.string})
SKIP_SCHEMA = vol.Schema({vol.Required("tag"): cv.string, vol.Optional("skip", default=True): cv.boolean})
SNOOZE_SCHEMA = vol.Schema(
    {vol.Required("device_id"): cv.string, vol.Optional("minutes"): vol.All(vol.Coerce(int), vol.Range(1, 60))}
)
STOP_SCHEMA = vol.Schema({vol.Required("device_id"): cv.string})

PERSON_PREFS = {
    vol.Optional("briefing"): bool,
    vol.Optional("prompt"): vol.All(str, vol.Length(max=PROMPT_MAX)),
    vol.Optional("media"): vol.All(str, vol.Length(max=MEDIA_MAX)),
    vol.Optional("notify"): vol.Any(None, str),
    vol.Optional("room_sensor"): vol.Any(None, str),
    vol.Optional("lights"): vol.In(LIGHTS),
    vol.Optional("make_sure_up"): bool,
    vol.Optional("skip_days_off"): bool,
}
OPTIONS = {
    vol.Optional("away_pause"): bool,
    vol.Optional("workday_entity"): vol.Any(None, str),
    vol.Optional("days_off_calendar"): vol.Any(None, str),
    vol.Optional("missed_alert"): bool,
    vol.Optional("get_ready_minutes"): vol.All(int, vol.Range(0, 180)),
    vol.Optional("make_sure_up_minutes"): vol.All(int, vol.Range(2, 60)),
    vol.Optional("make_sure_up_rerings"): vol.All(int, vol.Range(1, 5)),
}


def _alarms(hass: HomeAssistant) -> Alarms:
    alarms = hass.data.get(DOMAIN, {}).get("alarms")
    if alarms is None:
        raise HomeAssistantError("Alarms are not set up")
    return alarms


def _person(hass: HomeAssistant, who: str | None) -> str | None:
    if not who:
        return None
    people = hass.data[DOMAIN]["people"]
    person = next((p for p in people.people.values() if p.person_entity_id == who), None) or people.find(who)
    if person is None and who in people.people:
        person = people.people[who]
    if person is None or person.guest:
        raise ServiceValidationError(f"LibreEcho doesn't know {who}")
    return person.id


def _days(names: list[str]) -> list[int]:
    return sorted({DAY_NAMES.index(n) for n in names})


@callback
def async_setup_alarm_services(hass: HomeAssistant) -> None:
    async def set_alarm(call: ServiceCall) -> ServiceResponse:
        data = call.data
        kwargs: dict[str, Any] = {}
        try:
            if data.get("at"):
                at = data["at"]
                kwargs["at"] = at if at.tzinfo else at.replace(tzinfo=dt_util.get_default_time_zone())
            elif data.get("time"):
                kwargs["hour"], kwargs["minute"] = parse_time(data["time"])
            else:
                raise ServiceValidationError("Give a time (HH:MM) or a date and time (at)")
            alarm = await _alarms(hass).async_set(
                data["device_id"], days=_days(data["days"]), label=data["label"], sound=data["sound"],
                media=data["media"], owner=_person(hass, data.get("person")), lights=data["lights"],
                make_sure_up=data["make_sure_up"], briefing=data.get("briefing"),
                skip_days_off=data["skip_days_off"], **kwargs,
            )
        except ServiceValidationError:
            raise
        except HomeAssistantError as err:
            raise ServiceValidationError(str(err)) from err
        due = _alarms(hass).next_due(alarm)
        return {"tag": alarm.tag, "next": due.isoformat() if due else None}

    async def cancel_alarm(call: ServiceCall) -> ServiceResponse:
        await _alarms(hass).async_cancel(call.data["tag"])
        return {"cancelled": call.data["tag"]}

    async def skip_alarm(call: ServiceCall) -> ServiceResponse:
        due = await _alarms(hass).async_skip(call.data["tag"], call.data["skip"])
        return {"skipped": due.isoformat() if due and call.data["skip"] else None}

    async def snooze_alarm(call: ServiceCall) -> ServiceResponse:
        minutes = await _alarms(hass).async_snooze(call.data["device_id"], call.data.get("minutes"))
        return {"minutes": minutes}

    async def stop_alarm(call: ServiceCall) -> ServiceResponse:
        return {"stopped": await _alarms(hass).async_stop_ringing(call.data["device_id"])}

    for name, handler, schema in (
        (SERVICE_SET_ALARM, set_alarm, SET_SCHEMA),
        (SERVICE_CANCEL_ALARM, cancel_alarm, TAG_SCHEMA),
        (SERVICE_SKIP_ALARM, skip_alarm, SKIP_SCHEMA),
        (SERVICE_SNOOZE_ALARM, snooze_alarm, SNOOZE_SCHEMA),
        (SERVICE_STOP_ALARM, stop_alarm, STOP_SCHEMA),
    ):
        hass.services.async_register(
            DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.OPTIONAL
        )


@callback
def async_unload_alarm_services(hass: HomeAssistant) -> None:
    for name in ALARM_SERVICES:
        hass.services.async_remove(DOMAIN, name)


# -- the Alarms tab ------------------------------------------------------------


@callback
def async_setup_alarm_ws(hass: HomeAssistant) -> None:
    for command in (ws_list, ws_save, ws_delete, ws_skip, ws_options, ws_person, ws_rule, ws_rule_delete):
        websocket_api.async_register_command(hass, command)


def _state(hass: HomeAssistant) -> dict[str, Any]:
    alarms = _alarms(hass)
    people = hass.data[DOMAIN]["people"]
    return {
        "alarms": alarms.listing(),
        "devices": [
            {"device_id": a.device_id, "name": a.name, "area": a.area_name, "on_echo": alarms.on_echo(a)}
            for a in async_get_voice_devices(hass)
        ],
        "people": [
            {"id": p.id, "name": p.name, "person_entity_id": p.person_entity_id, **alarms.people.get(p.id, {})}
            for p in people.household()
        ],
        "options": alarms.options,
        "rules": alarms.rules_listing(),
        "default_prompt": DEFAULT_PROMPT,
    }


@websocket_api.websocket_command({vol.Required("type"): "libreecho/alarms/list"})
@callback
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    connection.send_result(msg["id"], _state(hass))


def _error(connection: websocket_api.ActiveConnection, msg: dict, err: Exception) -> None:
    connection.send_error(msg["id"], "invalid", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/alarms/save",
        vol.Optional("tag"): str,
        vol.Optional("device_id"): str,
        vol.Optional("hour"): vol.All(int, vol.Range(0, 23)),
        vol.Optional("minute"): vol.All(int, vol.Range(0, 59)),
        vol.Optional("days"): [vol.All(int, vol.Range(0, 6))],
        vol.Optional("label"): vol.All(str, vol.Length(max=LABEL_MAX)),
        vol.Optional("sound"): vol.In(SOUNDS),
        vol.Optional("media"): vol.All(str, vol.Length(max=MEDIA_MAX)),
        vol.Optional("owner"): vol.Any(None, str),
        vol.Optional("lights"): vol.In(LIGHTS),
        vol.Optional("make_sure_up"): bool,
        vol.Optional("briefing"): vol.Any(None, bool),
        vol.Optional("skip_days_off"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    alarms = _alarms(hass)
    fields = {k: v for k, v in msg.items() if k not in ("type", "id", "tag")}
    try:
        if fields.get("owner") is not None and fields["owner"] not in hass.data[DOMAIN]["people"].people:
            raise HomeAssistantError("Unknown person")
        if msg.get("tag"):
            await alarms.async_update(msg["tag"], **fields)
        else:
            if "device_id" not in fields or "hour" not in fields or "minute" not in fields:
                raise HomeAssistantError("Choose a device and a time")
            await alarms.async_set(fields.pop("device_id"), **fields)
    except HomeAssistantError as err:
        _error(connection, msg, err)
        return
    connection.send_result(msg["id"], _state(hass))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/alarms/delete",
        vol.Optional("tag"): str,
        vol.Optional("device_id"): str,
        vol.Optional("echo_id"): int,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_delete(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    try:
        await _alarms(hass).async_cancel(msg.get("tag"), device_id=msg.get("device_id"), echo_id=msg.get("echo_id"))
    except HomeAssistantError as err:
        _error(connection, msg, err)
        return
    connection.send_result(msg["id"], _state(hass))


@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/alarms/skip", vol.Required("tag"): str, vol.Optional("skip", default=True): bool}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_skip(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    try:
        await _alarms(hass).async_skip(msg["tag"], msg["skip"])
    except HomeAssistantError as err:
        _error(connection, msg, err)
        return
    connection.send_result(msg["id"], _state(hass))


@websocket_api.websocket_command({vol.Required("type"): "libreecho/alarms/options", **OPTIONS})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_options(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    alarms = _alarms(hass)
    alarms.options.update({k: v for k, v in msg.items() if k not in ("type", "id")})
    alarms.save()
    await alarms.async_tick()
    connection.send_result(msg["id"], _state(hass))


@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/alarms/person", vol.Required("person_id"): str, **PERSON_PREFS}
)
@websocket_api.require_admin
@callback
def ws_person(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    alarms = _alarms(hass)
    if msg["person_id"] not in hass.data[DOMAIN]["people"].people:
        connection.send_error(msg["id"], "not_found", "Unknown person")
        return
    prefs = alarms.people.setdefault(msg["person_id"], {})
    prefs.update({k: v for k, v in msg.items() if k not in ("type", "id", "person_id")})
    if "prompt" in prefs and not prefs["prompt"].strip():
        prefs.pop("prompt")
    alarms.save()
    connection.send_result(msg["id"], _state(hass))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/alarms/rule",
        vol.Optional("rule_id"): str,
        vol.Required("calendar"): str,
        vol.Optional("words", default=""): vol.All(str, vol.Length(max=80)),
        vol.Required("offset_minutes"): vol.All(int, vol.Range(-24 * 60, 24 * 60)),
        vol.Required("device_id"): str,
        vol.Optional("owner"): vol.Any(None, str),
        vol.Optional("sound", default="auto"): vol.In(SOUNDS),
        vol.Optional("lights", default="off"): vol.In(LIGHTS),
        vol.Optional("make_sure_up", default=False): bool,
        vol.Optional("enabled", default=True): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_rule(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    alarms = _alarms(hass)
    try:
        await alarms.async_save_rule({k: v for k, v in msg.items() if k not in ("type", "id")})
    except HomeAssistantError as err:
        _error(connection, msg, err)
        return
    connection.send_result(msg["id"], _state(hass))


@websocket_api.websocket_command({vol.Required("type"): "libreecho/alarms/rule_delete", vol.Required("rule_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_rule_delete(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    await _alarms(hass).async_delete_rule(msg["rule_id"])
    connection.send_result(msg["id"], _state(hass))

