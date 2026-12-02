"""Intercom setup: "call the kitchen" finds the kitchen's Echo, checks it can
take a call, and starts the call on both Echos with each other's address and
one shared token. Audio never goes through Home Assistant."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, entity_registry as er, intent

from custom_components.libreecho.intercom import INTENT_CALL


@pytest.fixture
async def house(hass: HomeAssistant, echoes, setup_integration):
    areas = ar.async_get(hass)
    kitchen = areas.async_create("Kitchen", aliases={"cooking room"})
    lounge = areas.async_create("Lounge")
    calls: dict[str, list[dict]] = {}
    made = {}
    for node, mac, area, ip in (
        ("echo-kitchen", "02:00:00:00:00:01", kitchen, "192.168.1.21"),
        ("echo-lounge", "02:00:00:00:00:02", lounge, "192.168.1.22"),
    ):
        echo = await echoes.add(node, mac, area_id=area.id)
        esp = next(e for e in hass.config_entries.async_entries("esphome") if e.unique_id == mac)
        hass.config_entries.async_update_entry(esp, data={"host": ip})
        reg = er.async_get(hass)
        plain = mac.replace(":", "")
        state = reg.async_get_or_create("sensor", "esphome", f"{plain}-textsensor-intercom", config_entry=esp, device_id=echo.device_id)
        dnd = reg.async_get_or_create("switch", "esphome", f"{plain}-switch-do_not_disturb", config_entry=esp, device_id=echo.device_id)
        hass.states.async_set(state.entity_id, "idle")
        hass.states.async_set(dnd.entity_id, "off")
        prefix = node.replace("-", "_")
        calls[node] = []

        def recorder(name):
            @callback
            def record(call: ServiceCall) -> None:
                calls[name].append({"service": call.service, **call.data})
            return record

        hass.services.async_register("esphome", f"{prefix}_intercom_start", recorder(node))
        hass.services.async_register("esphome", f"{prefix}_intercom_end", recorder(node))
        made[node] = (echo, state.entity_id, dnd.entity_id)
    await setup_integration()
    return made, calls


async def call(hass, device_id, room):
    response = await intent.async_handle(hass, "test", INTENT_CALL, {"room": {"value": room}}, device_id=device_id)
    return response.speech["plain"]["speech"]


async def test_call_starts_both_ends_with_one_token(hass, house):
    made, calls = house
    lounge = made["echo-lounge"][0]
    assert await call(hass, lounge.device_id, "the kitchen") == "Calling the Kitchen."
    [callee] = calls["echo-kitchen"]
    [caller] = calls["echo-lounge"]
    assert callee == {"service": "echo_kitchen_intercom_start", "peer": "192.168.1.22", "token": caller["token"], "caller": False, "peer_room": "Lounge"}
    assert caller["peer"] == "192.168.1.21" and caller["caller"] is True and caller["peer_room"] == "Kitchen"
    assert len(caller["token"]) == 32 and int(caller["token"], 16) >= 0


async def test_aliases_and_refusals(hass, house):
    made, calls = house
    lounge, _, _ = made["echo-lounge"]
    kitchen, kitchen_state, kitchen_dnd = made["echo-kitchen"]
    assert await call(hass, lounge.device_id, "Cooking Room") == "Calling the Kitchen."
    calls["echo-kitchen"].clear()
    calls["echo-lounge"].clear()
    assert await call(hass, lounge.device_id, "garage") == "I don't know a room called garage."
    assert await call(hass, lounge.device_id, "lounge") == "You're already in the Lounge."
    hass.states.async_set(kitchen_dnd, "on")
    assert await call(hass, lounge.device_id, "kitchen") == "The Kitchen is on Do not disturb."
    hass.states.async_set(kitchen_dnd, "off")
    hass.states.async_set(kitchen_state, "connected")
    assert await call(hass, lounge.device_id, "kitchen") == "The Kitchen is already on a call."
    hass.states.async_set(kitchen_state, "unavailable")
    assert await call(hass, lounge.device_id, "kitchen") == "The Echo in the Kitchen is offline."
    assert await call(hass, None, "kitchen") == "Calls can only be made from an Echo."
    assert calls == {"echo-kitchen": [], "echo-lounge": []}


async def test_actions_and_llm_tool(hass, house):
    made, calls = house
    lounge = made["echo-lounge"][0]
    await hass.services.async_call("libreecho", "call", {"device_id": lounge.device_id, "room": "Kitchen"}, blocking=True)
    assert calls["echo-kitchen"][0]["caller"] is False
    with pytest.raises(HomeAssistantError, match="no Echo in the"):
        ar.async_get(hass).async_create("Garage")
        await hass.services.async_call("libreecho", "call", {"device_id": lounge.device_id, "room": "Garage"}, blocking=True)
    await hass.services.async_call("libreecho", "hang_up", {"device_id": lounge.device_id}, blocking=True)
    assert calls["echo-lounge"][-1]["service"] == "echo_lounge_intercom_end"
    # Registered intents are what Home Assistant offers LLM agents as tools.
    handler = next(h for h in intent.async_get(hass) if h.intent_type == INTENT_CALL)
    assert set(handler.slot_schema) == {"room"} and handler.platforms is None


async def test_old_firmware_is_told(hass, house):
    made, _ = house
    hass.services.async_remove("esphome", "echo_kitchen_intercom_start")
    assert await call(hass, made["echo-lounge"][0].device_id, "kitchen") == "The Echo in the Kitchen needs a firmware update for calls."
