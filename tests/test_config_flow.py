"""Config flow and repairs."""

from __future__ import annotations

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.libreecho.const import DOMAIN
from custom_components.libreecho.repairs import async_create_fix_flow


async def test_user_flow_single_entry(hass, echoes):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def _fix(hass, issue_id):
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    flow = await async_create_fix_flow(hass, issue_id, issue.data)
    flow.hass = hass
    flow.issue_id = issue_id
    flow.flow_id = "test"
    flow.handler = DOMAIN
    return flow


async def test_choose_room_existing_area(hass, echoes, setup_integration):
    echo = await echoes.add("echo-a", "02:00:00:00:00:01", room="")
    await setup_integration()
    den = ar.async_get(hass).async_create("Den")
    flow = await _fix(hass, f"choose_room_{echo.device_id}")
    result = await flow.async_step_init()
    assert result["step_id"] == "choose"
    result = await flow.async_step_choose({})
    assert result["errors"] == {"base": "no_area"}
    result = await flow.async_step_choose({"area": den.id})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert dr.async_get(hass).async_get(echo.device_id).area_id == den.id
    assert echo.room_calls == ["Den"]
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"choose_room_{echo.device_id}") is None


async def test_choose_room_new_area(hass, echoes, setup_integration):
    echo = await echoes.add("echo-a", "02:00:00:00:00:01", room="")
    await setup_integration()
    flow = await _fix(hass, f"choose_room_{echo.device_id}")
    await flow.async_step_choose({"new_area": "Studio"})
    await hass.async_block_till_done()
    studio = ar.async_get(hass).async_get_area_by_name("Studio")
    assert studio and dr.async_get(hass).async_get(echo.device_id).area_id == studio.id


async def test_unknown_room_create(hass, echoes, setup_integration):
    echo = await echoes.add("echo-a", "02:00:00:00:00:01", room="Attic")
    await setup_integration()
    flow = await _fix(hass, f"unknown_room_{echo.device_id}")
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["create_area", "choose"]
    await flow.async_step_create_area()
    await hass.async_block_till_done()
    attic = ar.async_get(hass).async_get_area_by_name("Attic")
    assert dr.async_get(hass).async_get(echo.device_id).area_id == attic.id
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_room_{echo.device_id}") is None
    assert echo.room_calls == []  # The Echo already says Attic.


async def test_options_pick_what_voice_id_wraps(hass, echoes, setup_integration):
    entry = await setup_integration()
    assert hass.states.get("conversation.speaker_aware_assistant") is None
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"agent_id": "conversation.home_assistant"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {"agent_id": "conversation.home_assistant"}
    assert hass.states.get("conversation.speaker_aware_assistant") is not None
