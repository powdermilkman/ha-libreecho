"""The built-in audiobooks plugin: the speaker's own Music Assistant user and player."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.libreecho.const import DOMAIN

from .test_people import ask, household  # noqa: F401
from .test_plugins import tools_for, unwrap
from .test_voice_id import voice_id  # noqa: F401

USERS = {"austin"}


def music_assistant(hass, device_name):
    entry = MockConfigEntry(domain="music_assistant")
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("music_assistant", "up9cdd921a")}, name=device_name,
    )
    player = er.async_get(hass).async_get_or_create(
        "media_player", "music_assistant", "up9cdd921a", config_entry=entry, device_id=device.id
    )
    calls: list = []

    def check(call: ServiceCall) -> None:
        user = call.data.get("username")
        if user is not None and user not in USERS:
            raise HomeAssistantError(f"The username {user} does not exist on the Music Assistant server")

    async def get_library(call: ServiceCall):
        check(call)
        calls.append(("get_library", dict(call.data)))
        book = "Brute Force" if call.data.get("username") == "austin" else "Stormy Weather"
        return {"items": [{"uri": "library://audiobook/195", "name": book}]}

    async def search(call: ServiceCall):
        check(call)
        calls.append(("search", dict(call.data)))
        return {"audiobooks": [{"uri": "library://audiobook/91", "name": "Surface Detail"}]}

    async def play_media(call: ServiceCall):
        check(call)
        calls.append(("play_media", dict(call.data)))

    hass.services.async_register("music_assistant", "get_library", get_library, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("music_assistant", "search", search, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("music_assistant", "play_media", play_media)
    return entry, player.entity_id, calls


@pytest.fixture
def ma(hass):
    """Make a Music Assistant stand-in; leave it unloaded so teardown doesn't import the real one."""
    made = []

    def make(device_name):
        result = music_assistant(hass, device_name)
        made.append(result[0])
        return result

    yield make
    for entry in made:
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def run(hass, device_id, name, args=None):
    tools = await tools_for(hass, device_id)
    tool = tools[f"libreecho__audiobooks_{name}"]
    return unwrap(await tool.async_call(
        hass,
        llm.ToolInput(tool_name=tool.name, tool_args=args or {}),
        llm.LLMContext(platform="test", context=Context(), language="en",
                       assistant="conversation", device_id=device_id),
    ))


async def test_resumes_the_speakers_own_book_on_the_matching_player(hass, household, ma):
    echo = dr.async_get(hass).async_get(household.echo.device_id)
    entry, player, calls = ma((echo.name or "").upper())  # name match ignores case
    await ask(hass, "play my audiobook", household, 1000)
    result = await run(hass, household.echo.device_id, "play")
    assert result == {"playing": "Brute Force", "player": player, "for": "Austin"}
    assert calls[-1] == ("play_media", {
        "entity_id": player, "media_id": "library://audiobook/195",
        "media_type": "audiobook", "username": "austin",
    })


async def test_title_search_and_setting_override(hass, household, hass_ws_client, ma):
    from .test_voice_id import ws  # noqa: PLC0415

    echo = dr.async_get(hass).async_get(household.echo.device_id)
    _, player, calls = ma(echo.name)
    client = await hass_ws_client(hass)
    await ws(client, {
        "type": "libreecho/plugins/person_setting", "key": "audiobooks",
        "person_id": household.person.id, "field": "ma_user", "value": "nobody",
    })
    await ask(hass, "play surface detail", household, 1000)
    result = await run(hass, household.echo.device_id, "play", {"title": "surface detail"})
    assert "error" in result and "nobody" in result["error"]
    USERS.add("nobody")
    try:
        result = await run(hass, household.echo.device_id, "play", {"title": "surface detail"})
    finally:
        USERS.discard("nobody")
    assert result["playing"] == "Surface Detail"
    assert calls[-1][1]["username"] == "nobody"


async def test_unknown_voice_uses_the_shared_account(hass, household, ma):
    echo = dr.async_get(hass).async_get(household.echo.device_id)
    _, player, calls = ma(echo.name)
    await ask(hass, "what was I listening to", household, 2000)  # a voice nobody named
    result = await run(hass, household.echo.device_id, "recent")
    assert result == {"for": None, "books": ["Stormy Weather"]}
    assert "username" not in calls[-1][1]


async def test_no_tools_without_music_assistant(hass, household):
    tools = await tools_for(hass, household.echo.device_id)
    assert not any(name.startswith("libreecho__audiobooks") for name in tools)
    assert "audiobooks" in hass.data[DOMAIN]["plugins"].running
