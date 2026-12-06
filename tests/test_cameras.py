"""The built-in Cameras plugin: pick a camera, send its snapshot to the vision model."""

from __future__ import annotations

from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context, ServiceCall, SupportsResponse
from homeassistant.helpers import area_registry as ar, entity_registry as er, llm

from custom_components.libreecho import models
from custom_components.libreecho.const import DOMAIN

from .test_people import household  # noqa: F401
from .test_plugins import tools_for, unwrap
from .test_voice_id import voice_id  # noqa: F401

TOOL = "libreecho__cameras_look"


def cameras(hass):
    reg = er.async_get(hass)
    drive = ar.async_get(hass).async_create("Driveway")
    for object_id, name, area in (
        ("driveway_2", "Driveway", drive.id),
        ("driveway_fluent", "Driveway Fluent", drive.id),
        ("backyard", "Backyard", None),
        ("printer", "Printer Case", None),
    ):
        entry = reg.async_get_or_create("camera", "test", object_id, suggested_object_id=object_id)
        if area:
            reg.async_update_entity(entry.entity_id, area_id=area)
        hass.states.async_set(entry.entity_id, "idle", {"friendly_name": name})
    hass.states.async_set("ai_task.claude", "unknown", {"supported_features": 3})
    hass.states.async_set("ai_task.text_only", "unknown", {"supported_features": 1})


def fake_model(hass, monkeypatch, entity="ai_task.claude", answer="A grey car is parked."):
    asked: list[dict] = []

    async def generate(call: ServiceCall):
        asked.append(dict(call.data))
        return {"data": answer}

    hass.services.async_register("ai_task", "generate_data", generate, supports_response=SupportsResponse.ONLY)
    real = models.model_for
    monkeypatch.setattr(
        models, "model_for", lambda hass, role: entity if role == models.VISION else real(hass, role)
    )
    return asked


async def look(hass, device_id, args):
    tools = await tools_for(hass, device_id)
    tool = tools[TOOL]
    return unwrap(await tool.async_call(
        hass,
        llm.ToolInput(tool_name=tool.name, tool_args=args),
        llm.LLMContext(platform="test", context=Context(), language="en",
                       assistant="conversation", device_id=device_id),
    ))


async def test_looks_at_the_named_camera(hass, household, monkeypatch):
    cameras(hass)
    asked = fake_model(hass, monkeypatch)
    result = await look(hass, household.echo.device_id, {"camera": "driveway", "question": "is there a car?"})
    assert result == {"camera": "Driveway", "description": "A grey car is parked."}
    [data] = asked
    assert data["entity_id"] == "ai_task.claude"
    assert data["attachments"] == [
        {"media_content_id": "media-source://camera/camera.driveway_2", "media_content_type": "image/jpeg"}
    ]
    assert "is there a car?" in data["instructions"]


async def test_word_match_alias_and_all(hass, household, monkeypatch):
    cameras(hass)
    asked = fake_model(hass, monkeypatch)
    er.async_get(hass).async_update_entity("camera.backyard", aliases={"back garden"})
    await look(hass, household.echo.device_id, {"camera": "back garden"})
    assert asked[-1]["attachments"][0]["media_content_id"].endswith("camera.backyard")
    await look(hass, household.echo.device_id, {"camera": "fluent driveway cam"})
    assert asked[-1]["attachments"][0]["media_content_id"].endswith("camera.driveway_fluent")
    await look(hass, household.echo.device_id, {"camera": "all"})
    ids = [a["media_content_id"].rsplit("/", 1)[1] for a in asked[-1]["attachments"]]
    assert "camera.driveway_2" in ids and "camera.driveway_fluent" not in ids, "one per area"


async def test_exposed_cameras_only_once_any_are_exposed(hass, household, monkeypatch):
    cameras(hass)
    fake_model(hass, monkeypatch)
    async_expose_entity(hass, "conversation", "camera.backyard", True)
    result = await look(hass, household.echo.device_id, {"camera": "driveway"})
    assert result["error"] == "No camera called driveway"
    assert result["cameras"] == ["Backyard"]
    result = await look(hass, household.echo.device_id, {})
    assert result["camera"] == "Backyard", "the only camera needs no name"


async def test_asks_which_camera_and_needs_a_vision_model(hass, household, monkeypatch):
    cameras(hass)
    fake_model(hass, monkeypatch, entity="ai_task.text_only")
    result = await look(hass, household.echo.device_id, {"camera": "driveway"})
    assert "Vision model" in result["error"]
    fake_model(hass, monkeypatch)
    result = await look(hass, household.echo.device_id, {})
    assert result["error"] == "Which camera?" and "Driveway" in result["cameras"]


async def test_vision_falls_back_only_to_a_model_that_sees(hass, household):
    cameras(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    # Change options without a reload.
    object.__setattr__(entry, "options", {**entry.options, "research_model": "ai_task.text_only"})
    assert models.model_for(hass, models.VISION) is None
    object.__setattr__(entry, "options", {**entry.options, "background_model": "ai_task.claude"})
    assert models.model_for(hass, models.VISION) == "ai_task.claude"
    object.__setattr__(entry, "options", {**entry.options, "vision_model": "ai_task.text_only"})
    assert models.model_for(hass, models.VISION) == "ai_task.text_only", "a chosen model is used as is"


async def test_no_tool_without_cameras(hass, household):
    tools = await tools_for(hass, household.echo.device_id)
    assert TOOL not in tools
