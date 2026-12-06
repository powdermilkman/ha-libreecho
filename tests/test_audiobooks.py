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
STARTS = {"on": True}  # whether the fake player starts when asked to play


def ma_player(hass, entry, uid, device_name, state="idle", area_id=None):
    """Another Music Assistant player, as a replaced one is left behind."""
    if entry is None:
        entry = MockConfigEntry(domain="music_assistant")
        entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("music_assistant", uid)}, name=device_name,
    )
    if area_id:
        dr.async_get(hass).async_update_device(device.id, area_id=area_id)
    player = er.async_get(hass).async_get_or_create(
        "media_player", "music_assistant", uid, config_entry=entry, device_id=device.id
    )
    hass.states.async_set(player.entity_id, state, {"friendly_name": device_name})
    return player.entity_id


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
    hass.states.async_set(player.entity_id, "idle", {"friendly_name": device_name})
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
        if STARTS["on"]:
            hass.states.async_set(call.data["entity_id"], "playing", {"friendly_name": "player"})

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


async def test_skips_a_replaced_player_that_is_unavailable(hass, household, ma):
    echo = dr.async_get(hass).async_get(household.echo.device_id)
    # Music Assistant's old player for the same Echo, kept with the same name,
    # registered first so only its being unavailable can pass it over.
    old = ma_player(hass, None, "up662212b6", echo.name, state="unavailable")
    _, player, calls = ma(echo.name)
    assert old != player
    await ask(hass, "play my audiobook", household, 1000)
    result = await run(hass, household.echo.device_id, "play")
    assert result["player"] == player
    assert calls[-1][1]["entity_id"] == player


async def test_says_so_when_the_player_does_not_start(hass, household, ma, monkeypatch):
    from custom_components.libreecho.builtin import audiobooks  # noqa: PLC0415

    monkeypatch.setattr(audiobooks, "START_TIMEOUT", 0.3)
    echo = dr.async_get(hass).async_get(household.echo.device_id)
    _, player, _ = ma(echo.name)
    await ask(hass, "play my audiobook", household, 1000)
    STARTS["on"] = False
    try:
        result = await run(hass, household.echo.device_id, "play")
    finally:
        STARTS["on"] = True
    assert "did not start" in result["error"]


async def test_says_so_when_the_only_player_is_unavailable(hass, household, ma):
    echo = dr.async_get(hass).async_get(household.echo.device_id)
    _, player, calls = ma(echo.name)
    hass.states.async_set(player, "unavailable")
    await ask(hass, "play my audiobook", household, 1000)
    result = await run(hass, household.echo.device_id, "play")
    assert "unavailable" in result["error"]
    assert not any(c[0] == "play_media" for c in calls)


async def test_the_agent_is_told_which_player_is_this_device(hass, household, ma):
    echo = dr.async_get(hass).async_get(household.echo.device_id)
    entry, player, _ = ma("Bedroom Echo")
    ma_player(hass, entry, "up662212b6", "Bedroom Echo", state="unavailable")
    if echo.name.casefold().replace(" ", "") != "bedroomecho":
        dr.async_get(hass).async_update_device(echo.id, name_by_user="bedroom echo")
    await ask(hass, "play some music by 311", household, 1000)
    prompt = household.agent.inputs[-1].extra_system_prompt
    assert 'player_name "Bedroom Echo"' in prompt
    assert prompt.startswith("The person speaking is Austin")


async def test_no_player_line_without_a_music_assistant_player(hass, household):
    await ask(hass, "play some music", household, 1000)
    assert "player_name" not in household.agent.inputs[-1].extra_system_prompt
