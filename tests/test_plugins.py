"""Plugins, device adapters, building-block actions and model roles."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import voluptuous as vol

from homeassistant.components import conversation
from homeassistant.core import Context, ServiceCall, SupportsResponse, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    llm,
)

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.libreecho import models
from custom_components.libreecho.adapters import (
    GLOW,
    SOUND,
    SPEAK,
    async_get_adapter,
    async_get_voice_devices,
)
from custom_components.libreecho.const import (
    CONF_AGENT,
    CONF_BACKGROUND_MODEL,
    CONF_STT_ENTITY,
    DOMAIN,
)
from custom_components.libreecho.plugins import (
    ContextLine,
    LibreEchoPlugin,
    PanelTab,
    PersonField,
    PluginTool,
)

from .test_people import ask, household, prompt  # noqa: F401
from .test_voice_id import AGENT_ENTITY, voice_id, ws  # noqa: F401


class WhoTool(PluginTool):
    name = "who"
    description = "Says who is asking"
    parameters = vol.Schema({vol.Optional("loud"): bool})

    async def async_run(self, turn, args, llm_context):
        return {"person": turn.person.name if turn and turn.person else None, "args": args}


class Fake(LibreEchoPlugin):
    key = "fake"
    name = "Fake"
    description = "For tests"
    version = "1.0"

    def __init__(self, lines=None, slow=False) -> None:
        self.lines = lines or [ContextLine("Fake says hi.", 10)]
        self.slow = slow
        self.after: list = []
        self.unloaded = False

    def tools(self, turn):
        if turn is not None and turn.confidence == "guest":
            return []
        return [WhoTool(self)]

    async def async_context(self, turn):
        if self.slow:
            await asyncio.sleep(5)
        return self.lines

    def person_fields(self):
        return [PersonField("account", "Account", "select", options=["a", "b"])]

    async def async_after_turn(self, turn, result):
        self.after.append((turn.text, result.response.speech["plain"]["speech"]))

    async def async_unload(self):
        self.unloaded = True

    def panel(self):
        return PanelTab("page", "Fake", "/fake.html")


def host(hass):
    return hass.data[DOMAIN]["plugins"]


async def tools_for(hass, device_id):
    api = await llm.async_get_api(
        hass,
        llm.LLM_API_ASSIST,
        llm.LLMContext(
            platform="test", context=Context(), language="en",
            assistant="conversation", device_id=device_id,
        ),
    )
    return {t.name: t for t in api.tools}


def unwrap(result):
    """A tool's data, after checking it came back as a ToolResult."""
    assert isinstance(result, llm.ToolResult), result
    assert result.error == ("error" in result.data)
    return result.data


async def test_plugin_tools_context_after_turn_and_tab(hass, household, hass_ws_client):
    plugin = Fake()
    await host(hass).async_add(plugin)
    await hass.async_block_till_done()

    await ask(hass, "hello", household, 1000)
    assert prompt(household).endswith("\n\nFake says hi.")
    await hass.async_block_till_done()
    assert plugin.after == [("hello", "ok")]

    tools = await tools_for(hass, household.echo.device_id)
    tool = tools["libreecho__fake_who"]
    result = await tool.async_call(
        hass,
        llm.ToolInput(tool_name=tool.name, tool_args={"loud": True}),
        llm.LLMContext(platform="test", context=Context(), language="en",
                       assistant="conversation", device_id=household.echo.device_id),
    )
    assert result == llm.ToolResult(data={"person": "Austin", "args": {"loud": True}})

    panel = hass.data["frontend_panels"]["libreecho"]
    # Plugin tabs, by plugin key, then Plugins last.
    assert [p["id"] for p in panel.config["pages"]][-3:] == ["fake-page", "memory-memories", "plugins"]

    client = await hass_ws_client(hass)
    listed = (await ws(client, {"type": "libreecho/plugins/list"}))["result"]
    [entry] = [p for p in listed["plugins"] if p["key"] == "fake"]
    assert any(p["key"] == "audiobooks" and p["builtin"] for p in listed["plugins"])
    assert entry["running"] and entry["tools"] == ["who"]
    assert listed["people"] == [{"id": household.person.id, "name": "Austin"}]
    res = await ws(client, {
        "type": "libreecho/plugins/person_setting", "key": "fake",
        "person_id": household.person.id, "field": "account", "value": "b",
    })
    assert res["success"], res
    assert plugin.api.person_setting(household.person.id, "account") == "b"
    assert plugin.api.people_with("account") == {household.person.id: "b"}
    bad = await ws(client, {
        "type": "libreecho/plugins/person_setting", "key": "fake",
        "person_id": household.person.id, "field": "account", "value": "zzz",
    })
    assert not bad["success"]

    assert (await ws(client, {"type": "libreecho/plugins/enable", "key": "fake", "enabled": False}))["success"]
    assert plugin.unloaded
    await hass.async_block_till_done()
    assert "libreecho__fake_who" not in await tools_for(hass, household.echo.device_id)
    await ask(hass, "again", household, 1000)
    assert "Fake says hi." not in prompt(household)


async def test_context_is_budgeted_by_priority_and_slow_plugins_skipped(hass, household):
    class Other(Fake):
        key = "other"

    await host(hass).async_add(Fake([ContextLine("x" * 1495, 90), ContextLine("Important.", 1)]))
    await host(hass).async_add(Other(slow=True))
    await ask(hass, "hello", household, 1000)
    extra = prompt(household).split("\n\n", 1)[1]
    assert extra == "Important."  # the long low-priority line no longer fits; the slow plugin is skipped


async def test_newer_api_plugin_is_not_loaded(hass, household):
    class Future(Fake):
        key = "future"
        api_version = 99

    await host(hass).async_add(Future())
    assert "future" not in host(hass).running
    assert ir.async_get(hass).async_get_issue(DOMAIN, "plugin_api_future")


async def test_plugins_are_found_as_integration_platforms(hass, household):
    platform = SimpleNamespace()

    async def async_get_plugin(_hass):
        return Fake()

    platform.async_get_plugin = async_get_plugin
    await host(hass).async_add_platform("my_plugin", platform)
    await host(hass).async_add_platform("my_plugin", platform)  # once only
    assert host(hass).running == {"audiobooks", "browser", "calendar", "cameras", "expert", "fake", "memory"}  # six are built in


# -- device adapters and the actions ---------------------------------------


def echo_actions(hass, node):
    calls: list = []
    for action in ("announce", "play_sound", "set_ambient", "clear_ambient"):

        @callback
        def handler(call: ServiceCall, action=action) -> None:
            calls.append((action, dict(call.data)))

        hass.services.async_register("esphome", f"{node}_{action}", handler)
    return calls


async def add_satellite(hass, name="Voice PE", light=True):
    entry = MockConfigEntry(domain="esphome_other")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("x", name)}, name=name, manufacturer="Nabu Casa",
    )
    reg = er.async_get(hass)
    sat = reg.async_get_or_create("assist_satellite", "x", f"{name}-sat", config_entry=entry, device_id=device.id)
    lamp = None
    if light:
        lamp = reg.async_get_or_create("light", "x", f"{name}-led", config_entry=entry, device_id=device.id)
        hass.states.async_set(lamp.entity_id, "off", {"effect_list": ["Slow pulse", "Rainbow"]})
    calls: list = []
    for domain, service in (("assist_satellite", "announce"), ("light", "turn_on"), ("light", "turn_off")):

        @callback
        def handler(call: ServiceCall, key=f"{domain}.{service}") -> None:
            calls.append((key, dict(call.data)))

        hass.services.async_register(domain, service, handler)
    return SimpleNamespace(device_id=device.id, satellite=sat.entity_id, light=lamp and lamp.entity_id, calls=calls)


async def test_adapters_for_echo_and_satellite(hass, household):
    echo_calls = echo_actions(hass, "echo_kitchen")
    sat = await add_satellite(hass)
    echo = async_get_adapter(hass, household.echo.device_id)
    assert echo.kind == "libreecho" and {SPEAK, SOUND, GLOW} <= echo.capabilities
    other = async_get_adapter(hass, sat.device_id)
    assert other.kind == "assist_satellite" and other.capabilities == {SPEAK, GLOW}
    assert {a.device_id for a in async_get_voice_devices(hass)} == {household.echo.device_id, sat.device_id}

    await hass.services.async_call(DOMAIN, "glow", {"colour": "#ffb000", "name": "inbox"}, blocking=True)
    assert ("set_ambient", {"name": "inbox", "colour": "#FFB000", "effect": "Breathe", "brightness": 60, "minutes": 0}) in echo_calls
    turn_on = next(d for k, d in sat.calls if k == "light.turn_on")
    assert turn_on["rgb_color"] == [255, 176, 0] and turn_on["effect"] == "Slow pulse"

    response = await hass.services.async_call(
        DOMAIN, "say", {"message": "Dinner", "device_id": sat.device_id}, blocking=True, return_response=True
    )
    assert response == {"device_ids": [sat.device_id]}
    assert ("assist_satellite.announce", {"entity_id": sat.satellite, "message": "Dinner", "preannounce": False}) in sat.calls

    with pytest.raises(Exception):
        await hass.services.async_call(DOMAIN, "glow", {"colour": "orange"}, blocking=True)


async def test_say_to_a_person_goes_where_they_were_heard(hass, household):
    calls = echo_actions(hass, "echo_kitchen")
    await ask(hass, "hi", household, 1000)
    await hass.services.async_call(DOMAIN, "say", {"message": "Hello", "person": "person.austin"}, blocking=True)
    assert calls == [("announce", {"text": "Hello"})]


async def test_do_not_disturb_holds_glows_and_speech(hass, household):
    calls = echo_actions(hass, "echo_kitchen")
    reg = er.async_get(hass)
    dnd = reg.async_get_or_create(
        "switch", "esphome", "02:00:00:00:00:01/0/switch/Do not disturb",
        device_id=household.echo.device_id,
    )
    hass.states.async_set(dnd.entity_id, "on")
    response = await hass.services.async_call(
        DOMAIN, "glow", {"name": "inbox"}, blocking=True, return_response=True
    )
    assert response == {"device_ids": []}
    await hass.services.async_call(DOMAIN, "clear_glow", {"name": "inbox"}, blocking=True)
    assert calls == [("clear_ambient", {"name": "inbox"})]


# -- model roles -----------------------------------------------------------


async def test_model_roles_fall_back_and_answer(hass, household):
    assert models.model_for(hass, models.VOICE) == household.entry.options[CONF_AGENT]
    assert models.model_for(hass, models.BACKGROUND) == household.entry.options[CONF_AGENT]
    assert await models.async_ask(hass, models.RESEARCH, "hi") == "ok"

    async def generate(call: ServiceCall):
        return {"data": {"echo": call.data["instructions"], "task": call.data["task_name"]}}

    hass.services.async_register(
        "ai_task", "generate_data", generate, supports_response=SupportsResponse.ONLY
    )
    hass.config_entries.async_update_entry(
        household.entry,
        options={**household.entry.options, CONF_BACKGROUND_MODEL: "ai_task.local"},
    )
    await hass.async_block_till_done()
    assert models.model_for(hass, models.BACKGROUND) == "ai_task.local"
    answer = await models.async_ask(
        hass, models.BACKGROUND, "pick memories", structure={"x": {"selector": {"text": {}}}}
    )
    assert answer == {"echo": "pick memories", "task": "LibreEcho"}


async def test_plugin_tools_return_tool_results(hass, household):
    """Home Assistant gets ToolResults, so it logs no deprecation, and dict
    errors are marked as failed calls."""
    class FailTool(PluginTool):
        name = "fail"
        description = "Always fails"

        async def async_run(self, turn, args, llm_context):
            return {"error": "Nope."}

    class Failing(Fake):
        key = "failing"

        def tools(self, turn):
            return [WhoTool(self), FailTool(self)]

    await host(hass).async_add(Failing())
    await hass.async_block_till_done()
    api = await llm.async_get_api(
        hass,
        llm.LLM_API_ASSIST,
        llm.LLMContext(
            platform="test", context=Context(), language="en",
            assistant="conversation", device_id=household.echo.device_id,
        ),
    )
    with patch("homeassistant.helpers.frame.report_usage") as report:
        ok = await api.async_call_tool(llm.ToolInput(tool_name="libreecho__failing_who", tool_args={}))
        failed = await api.async_call_tool(llm.ToolInput(tool_name="libreecho__failing_fail", tool_args={}))
    assert ok == llm.ToolResult(data={"person": None, "args": {}})
    assert failed == llm.ToolResult(data={"error": "Nope."}, error=True)
    report.assert_not_called()


async def test_echo_speaks_in_its_pipeline_voice_when_it_can(hass, household):
    """With an Assist satellite that announces, the Echo's speech uses the
    pipeline's text-to-speech (the assistant's voice), not its built-in one."""
    echo_calls = echo_actions(hass, "echo_kitchen")
    sat_calls: list = []

    @callback
    def announce(call: ServiceCall) -> None:
        sat_calls.append(dict(call.data))

    hass.services.async_register("assist_satellite", "announce", announce)
    entry = hass.config_entries.async_entries("esphome")[0] if hass.config_entries.async_entries("esphome") else None
    sat = er.async_get(hass).async_get_or_create(
        "assist_satellite", "esphome", "echo-kitchen-sat",
        config_entry=entry, device_id=household.echo.device_id,
    )
    hass.states.async_set(sat.entity_id, "idle", {"supported_features": 3})
    await hass.services.async_call(DOMAIN, "say", {"message": "Dinner", "device_id": household.echo.device_id}, blocking=True)
    assert sat_calls == [{"entity_id": sat.entity_id, "message": "Dinner", "preannounce": False}]
    assert not [c for c in echo_calls if c[0] == "announce"]

    hass.states.async_set(sat.entity_id, "unavailable", {"supported_features": 3})
    await hass.services.async_call(DOMAIN, "say", {"message": "Dinner", "device_id": household.echo.device_id}, blocking=True)
    assert echo_calls[-1] == ("announce", {"text": "Dinner"})
