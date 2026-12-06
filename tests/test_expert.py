"""The built-in Expert plugin: the voice model hands hard questions to the research model."""

from __future__ import annotations

import asyncio

from homeassistant.core import Context
from homeassistant.helpers import llm

from custom_components.libreecho import models
from custom_components.libreecho.builtin import expert as expert_module
from custom_components.libreecho.const import DOMAIN

from .test_people import ask, household  # noqa: F401
from .test_plugins import tools_for
from .test_voice_id import voice_id  # noqa: F401

TOOL = "libreecho__expert_ask"


def research_is(monkeypatch, model):
    real = models.model_for
    monkeypatch.setattr(
        models, "model_for", lambda hass, role: model if role == models.RESEARCH else real(hass, role)
    )


def plugin(hass):
    return hass.data[DOMAIN]["plugins"].plugins["expert"]


async def call(hass, device_id, args):
    tool = (await tools_for(hass, device_id))[TOOL]
    result = await tool.async_call(
        hass,
        llm.ToolInput(tool_name=tool.name, tool_args=args),
        llm.LLMContext(platform="test", context=Context(), language="en",
                       assistant="conversation", device_id=device_id),
    )
    # A dict, or a ToolResult wrapping one once tools return those.
    return getattr(result, "data", result)


async def test_only_offered_when_something_stronger_is_set(hass, household, monkeypatch):
    await ask(hass, "hello", household, 1000)
    device = household.echo.device_id
    research_is(monkeypatch, None)
    assert TOOL not in await tools_for(hass, device)
    research_is(monkeypatch, models.model_for(hass, models.VOICE))
    assert TOOL not in await tools_for(hass, device)
    research_is(monkeypatch, "conversation.speaker_aware_assistant")
    assert TOOL not in await tools_for(hass, device)
    research_is(monkeypatch, "conversation.claude_conversation")
    assert TOOL in await tools_for(hass, device)
    turn = hass.data[DOMAIN]["people"].current(device)
    [line] = await plugin(hass).async_context(turn)
    assert "expert ask" in line.text


async def test_answers_within_the_request_and_cannot_ask_itself(hass, household, monkeypatch):
    research_is(monkeypatch, "conversation.claude_conversation")
    asked = []

    async def fake_ask(hass, role, prompt, **kwargs):
        # The expert's own request must not offer the tool again.
        asked.append((role, prompt, kwargs["instructions"], await tools_for(hass, None)))
        return "Drive: 55 min plus 15 to park.\nTrain: 40 min.\n\n**Answer:** Take the train:\nit's 30 minutes quicker. "

    await ask(hass, "should I drive or take the train", household, 1000)
    await hass.async_block_till_done(wait_background_tasks=True)
    monkeypatch.setattr(models, "async_ask", fake_ask)
    result = await call(hass, household.echo.device_id, {
        "question": "Drive or train to Leeds at 8am?", "notes": "They hate parking.",
    })
    assert result == {
        "answer": "Take the train: it's 30 minutes quicker.",
        "working": "Drive: 55 min plus 15 to park. Train: 40 min.",
    }
    [(role, prompt, instructions, inner_tools)] = asked
    assert role == models.RESEARCH
    assert "Drive or train to Leeds at 8am?" in prompt and "They hate parking." in prompt
    assert "The person asking is Austin" in instructions
    assert TOOL not in inner_tools


async def test_slow_answers_wait_in_the_inbox(hass, household, monkeypatch):
    research_is(monkeypatch, "conversation.claude_conversation")
    monkeypatch.setattr(expert_module, "WAIT_SECONDS", 0.01)
    release = asyncio.Event()

    async def fake_ask(hass, role, prompt, **kwargs):
        await release.wait()
        return "Working... Answer: About 4,200 pounds a year."

    await ask(hass, "work out the mortgage", household, 1000)
    await hass.async_block_till_done(wait_background_tasks=True)
    monkeypatch.setattr(models, "async_ask", fake_ask)
    result = await call(hass, household.echo.device_id, {"question": "What would overpaying save?"})
    assert result["pending"] is True
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    [item] = hass.data[DOMAIN]["inbox"].store.glowing_for(household.echo.device_id)
    assert item.person_id == household.person.id
    assert item.source == "expert" and item.text.startswith("About 4,200 pounds a year")


async def test_strangers_are_not_left_a_message(hass, household, monkeypatch):
    research_is(monkeypatch, "conversation.claude_conversation")
    monkeypatch.setattr(expert_module, "WAIT_SECONDS", 0.01)

    async def fake_ask(hass, role, prompt, **kwargs):
        await asyncio.sleep(10)

    await ask(hass, "a hard question", household, 2000)  # a voice nobody named
    await hass.async_block_till_done(wait_background_tasks=True)
    monkeypatch.setattr(models, "async_ask", fake_ask)
    result = await call(hass, household.echo.device_id, {"question": "Why is the sky blue?"})
    assert "took too long" in result["error"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.data[DOMAIN]["inbox"].store.glowing_for(household.echo.device_id) == []


def test_split_answer():
    split = expert_module.split_answer
    assert split("Just this.") == ("Just this.", "")
    assert split("Step 1: x. Step 2: y.\nAnswer: 10.6 years sooner, $205,600 saved.") == (
        "10.6 years sooner, $205,600 saved.", "Step 1: x. Step 2: y.",
    )
    # The last Answer wins; an empty one falls back to the working.
    assert split("answer: draft\nANSWER: final")[0] == "final"
    assert split("Some working. Answer:") == ("Some working.", "")
    assert split("x" * 3000 + " Answer: y")[1].startswith("...")
