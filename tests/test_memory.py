"""The built-in Memory plugin: remember, forget, context, automatic memories and the tab."""

from __future__ import annotations

from homeassistant.core import Context, ServiceCall, SupportsResponse
from homeassistant.helpers import llm

from custom_components.libreecho import models
from custom_components.libreecho.builtin import memory as memory_module
from custom_components.libreecho.const import DOMAIN

from .test_people import ask, household, prompt  # noqa: F401
from .test_plugins import tools_for, unwrap
from .test_voice_id import voice_id, ws  # noqa: F401


def plugin(hass):
    return hass.data[DOMAIN]["plugins"].plugins["memory"]


async def call(hass, device_id, name, args):
    tools = await tools_for(hass, device_id)
    tool = tools[f"libreecho__memory_{name}"]
    return unwrap(await tool.async_call(
        hass,
        llm.ToolInput(tool_name=tool.name, tool_args=args),
        llm.LLMContext(platform="test", context=Context(), language="en",
                       assistant="conversation", device_id=device_id),
    ))


async def test_remember_reaches_the_prompt_and_forget_removes_it(hass, household):
    await ask(hass, "remember that Enrie is allergic to cats", household, 1000)
    result = await call(hass, household.echo.device_id, "remember", {"text": "Enrie is allergic to cats"})
    assert result == {"remembered": "Enrie is allergic to cats"}
    [memory] = plugin(hass).current()
    assert memory.person_id == household.person.id and memory.source == "said"
    await call(hass, household.echo.device_id, "remember", {"text": "Enrie is allergic to cats."})
    assert len(plugin(hass).current()) == 1, "the same fact is kept once"

    await ask(hass, "can we get a kitten", household, 1000)
    assert "What you remember about this household: Enrie is allergic to cats." in prompt(household)

    result = await call(hass, household.echo.device_id, "forget", {"about": "cats allergy"})
    assert result == {"forgotten": ["Enrie is allergic to cats"]}
    assert plugin(hass).current() == []


async def test_strangers_get_no_memories_and_no_tools(hass, household):
    plugin(hass).add("Austin's PIN hint is the dog's birthday", household.person.id)
    await ask(hass, "what do you know", household, 2000)  # a voice nobody named
    assert "remember" not in prompt(household)
    tools = await tools_for(hass, household.echo.device_id)
    assert not any(name.startswith("libreecho__memory") for name in tools)


async def test_expired_memories_drop_and_many_are_ranked(hass, household, monkeypatch):
    p = plugin(hass)
    gone = p.add("Austin is in Leeds", household.person.id, days=7)
    gone.expires = "2000-01-01T00:00:00+00:00"
    assert p.current() == []
    monkeypatch.setattr(memory_module, "ALL_WHEN_AT_MOST", 2)
    for text in ("The bins go out on Tuesday", "Austin likes jazz", "The wifi password is on the fridge"):
        p.add(text, None)
    await ask(hass, "play some jazz", household, 1000)
    line = prompt(household).split("What you remember about this household: ")[1]
    assert line.startswith("Austin likes jazz")


async def test_automatic_memories_from_the_background_model(hass, household, monkeypatch):
    asked = []

    async def generate(call: ServiceCall):
        asked.append(call.data)
        return {"data": {"memories": [{"text": "Austin's sister Kim visits at Christmas", "days": 0}]}}

    hass.services.async_register("ai_task", "generate_data", generate, supports_response=SupportsResponse.ONLY)
    # Changing options would reload LibreEcho; pick the background model directly.
    real = models.model_for
    monkeypatch.setattr(
        models, "model_for",
        lambda hass, role: "ai_task.local" if role == models.BACKGROUND else real(hass, role),
    )
    await ask(hass, "my sister Kim is coming for Christmas", household, 1000)
    await hass.async_block_till_done()
    assert asked and "Austin said: my sister Kim is coming for Christmas" in asked[-1]["instructions"]
    assert [m.text for m in plugin(hass).current()] == ["Austin's sister Kim visits at Christmas"]
    assert plugin(hass).current()[0].source == "auto"


async def test_memories_tab(hass, household, hass_ws_client):
    client = await hass_ws_client(hass)
    await ws(client, {"type": "libreecho/memories/add", "text": "Dinner is at seven", "person_id": None})
    listed = (await ws(client, {"type": "libreecho/memories/list"}))["result"]
    assert listed["on"] and [m["text"] for m in listed["memories"]] == ["Dinner is at seven"]
    await ws(client, {"type": "libreecho/memories/delete", "memory_id": listed["memories"][0]["id"]})
    listed = (await ws(client, {"type": "libreecho/memories/list"}))["result"]
    assert listed["memories"] == []
    panel = hass.data["frontend_panels"]["libreecho"]
    assert "memory-memories" in [page["id"] for page in panel.config["pages"]]
