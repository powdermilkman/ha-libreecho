"""Echo intercom: "call the kitchen".

Home Assistant only sets the call up. This picks the Echo in the asked-for
room, checks it can take a call, makes a random session token, and calls the
ESPHome action ``intercom_start`` on both Echos with the other one's address.
The two Echos then send audio straight to each other (LibreEcho-UI
src/adapter/intercom.h); nothing streams through Home Assistant.

Reached three ways: the ``LibreEchoCall`` intent (offered to LLM agents as a
tool, with the asking Echo as the caller), and the ``libreecho.call`` and
``libreecho.hang_up`` actions for dashboards and automations.

Calls connect straight away, like a drop-in: the called Echo plays a tone and
shows the call on its ring. An Echo in Do not disturb, offline, or already on
a call is not called, and the caller is told why.
"""

from __future__ import annotations

import logging
import secrets
import socket

import voluptuous as vol

from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    intent,
)
from homeassistant.helpers.service import async_register_admin_service

from .const import (
    ACTION_INTERCOM_END,
    ACTION_INTERCOM_START,
    CALL_STATE_OBJECT_ID,
    DND_OBJECT_ID,
    DOMAIN,
)
from .devices import (
    ESPHOME_DOMAIN,
    _node_name,
    async_get_echoes,
    esphome_entry,
    is_echo,
    matches_object_id,
)
from .rooms import echo_room_name

_LOGGER = logging.getLogger(__name__)

INTENT_CALL = "LibreEchoCall"
SERVICE_CALL = "call"
SERVICE_HANG_UP = "hang_up"
BUSY_STATES = {"calling", "connected"}


class CallError(Exception):
    """The call can't be made; the message is what to say."""


@callback
def _area_by_words(hass: HomeAssistant, words: str) -> ar.AreaEntry | None:
    """An area by id, name or alias, ignoring case and a leading "the"."""
    areas = ar.async_get(hass)
    wanted = " ".join(words.casefold().split())
    for prefix in ("the ",):
        if wanted.startswith(prefix):
            wanted = wanted[len(prefix):]
    if area := areas.async_get_area(wanted):
        return area
    for area in areas.async_list_areas():
        names = [area.name, *area.aliases]
        if any(n.casefold() == wanted for n in names):
            return area
    return None


@callback
def _entity_state(hass: HomeAssistant, device_id: str, domain: str, object_id: str) -> str | None:
    for entry in er.async_entries_for_device(er.async_get(hass), device_id):
        if (
            entry.platform == ESPHOME_DOMAIN
            and entry.domain == domain
            and matches_object_id(entry.unique_id, object_id)
        ):
            state = hass.states.get(entry.entity_id)
            return state.state if state else STATE_UNAVAILABLE
    return None


async def _address(hass: HomeAssistant, device: dr.DeviceEntry) -> str:
    """The Echo's IPv4 address, from its ESPHome connection."""
    entry = esphome_entry(hass, device)
    host = entry.data.get("host") if entry else None
    if host:
        try:
            infos = await hass.loop.getaddrinfo(host, None, family=socket.AF_INET)
        except OSError:
            infos = []
        if infos:
            return infos[0][4][0]
    raise CallError(f"I can't find {device.name_by_user or device.name} on the network.")


@callback
def _ready_node(hass: HomeAssistant, device: dr.DeviceEntry, room: str) -> str:
    """The node name of an Echo that can take a call now, or a CallError."""
    node = _node_name(hass, device)
    if not node or not hass.services.has_service(ESPHOME_DOMAIN, f"{node}_{ACTION_INTERCOM_START}"):
        raise CallError(f"The Echo in the {room} needs a firmware update for calls.")
    state = _entity_state(hass, device.id, "sensor", CALL_STATE_OBJECT_ID)
    if state in (None, STATE_UNAVAILABLE):
        raise CallError(f"The Echo in the {room} is offline.")
    if state in BUSY_STATES:
        raise CallError(f"The {room} is already on a call.")
    if _entity_state(hass, device.id, "switch", DND_OBJECT_ID) == STATE_ON:
        raise CallError(f"The {room} is on Do not disturb.")
    return node


async def async_place_call(hass: HomeAssistant, caller_device_id: str | None, room_words: str) -> str:
    """Start a call from one Echo to the Echo in a room. Returns what to say."""
    devices = dr.async_get(hass)
    caller = devices.async_get(caller_device_id) if caller_device_id else None
    if caller is None or not is_echo(hass, caller):
        raise CallError("Calls can only be made from an Echo.")
    area = _area_by_words(hass, room_words)
    if area is None:
        raise CallError(f"I don't know a room called {room_words}.")
    room = area.name
    if caller.area_id == area.id:
        raise CallError(f"You're already in the {room}.")
    target_echo = next((e for e in async_get_echoes(hass) if e.area_id == area.id), None)
    if target_echo is None:
        raise CallError(f"There's no Echo in the {room}.")
    target = devices.async_get(target_echo.device_id)
    assert target is not None
    caller_room = (ar.async_get(hass).async_get_area(caller.area_id).name
                   if caller.area_id and ar.async_get(hass).async_get_area(caller.area_id) else "here")
    target_node = _ready_node(hass, target, room)
    caller_node = _ready_node(hass, caller, caller_room)
    caller_ip, target_ip = await _address(hass, caller), await _address(hass, target)
    token = secrets.token_hex(16)
    await hass.services.async_call(
        ESPHOME_DOMAIN,
        f"{target_node}_{ACTION_INTERCOM_START}",
        {"peer": caller_ip, "token": token, "caller": False, "peer_room": echo_room_name(caller_room)},
        blocking=True,
    )
    try:
        await hass.services.async_call(
            ESPHOME_DOMAIN,
            f"{caller_node}_{ACTION_INTERCOM_START}",
            {"peer": target_ip, "token": token, "caller": True, "peer_room": echo_room_name(room)},
            blocking=True,
        )
    except Exception:
        # The other Echo is already waiting for this call: tell it to stop,
        # so it is not left ringing for a caller that never joined.
        try:
            await hass.services.async_call(
                ESPHOME_DOMAIN, f"{target_node}_{ACTION_INTERCOM_END}", {}, blocking=True
            )
        except Exception:  # noqa: BLE001 - it gives up by itself after a while
            _LOGGER.debug("Could not cancel the call on %s", target_node)
        raise CallError(f"I couldn't start the call to the {room}.") from None
    return f"Calling the {room}."


async def async_hang_up(hass: HomeAssistant, device_id: str) -> None:
    device = dr.async_get(hass).async_get(device_id)
    if device is None or not is_echo(hass, device):
        raise HomeAssistantError("Not an Echo")
    node = _node_name(hass, device)
    if not node or not hass.services.has_service(ESPHOME_DOMAIN, f"{node}_{ACTION_INTERCOM_END}"):
        raise HomeAssistantError("This Echo's firmware has no calls")
    await hass.services.async_call(ESPHOME_DOMAIN, f"{node}_{ACTION_INTERCOM_END}", {}, blocking=True)


class CallIntent(intent.IntentHandler):
    """Call another room's Echo from the Echo you are talking to."""

    intent_type = INTENT_CALL
    description = (
        "Start a live two-way intercom call from the LibreEcho the user is talking to, "
        "to the LibreEcho in another room, e.g. 'call the kitchen'. room is the room's "
        "name. The call connects straight away; saying 'stop' hangs up."
    )
    slot_schema = {vol.Required("room"): cv.string}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        response = intent_obj.create_response()
        try:
            speech = await async_place_call(intent_obj.hass, intent_obj.device_id, slots["room"]["value"])
        except CallError as err:
            speech = str(err)
        response.async_set_speech(speech)
        return response


@callback
def async_setup_intercom(hass: HomeAssistant) -> None:
    intent.async_register(hass, CallIntent())

    async def call(service: ServiceCall) -> None:
        try:
            await async_place_call(hass, service.data["device_id"], service.data["room"])
        except CallError as err:
            raise HomeAssistantError(str(err)) from err

    async def hang_up(service: ServiceCall) -> None:
        await async_hang_up(hass, service.data["device_id"])

    # A call opens a microphone in another room, so only administrators (and
    # automations, which run without a user) may start one from Home Assistant.
    async_register_admin_service(
        hass, DOMAIN, SERVICE_CALL, call,
        schema=vol.Schema({vol.Required("device_id"): cv.string, vol.Required("room"): cv.string}),
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_HANG_UP, hang_up,
        schema=vol.Schema({vol.Required("device_id"): cv.string}),
    )


@callback
def async_unload_intercom(hass: HomeAssistant) -> None:
    intent.async_remove(hass, INTENT_CALL)
    hass.services.async_remove(DOMAIN, SERVICE_CALL)
    hass.services.async_remove(DOMAIN, SERVICE_HANG_UP)
