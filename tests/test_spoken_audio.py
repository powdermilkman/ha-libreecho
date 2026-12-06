"""No music visuals for audiobooks: the Echo hears set_spoken_audio while its
Music Assistant player reads a book or a podcast."""

from __future__ import annotations

from homeassistant.core import ServiceCall, State, callback
from homeassistant.helpers import entity_registry as er

from custom_components.libreecho.spoken_audio import is_spoken

from .test_audiobooks import ma_player

BOOK = {"media_content_type": "music", "media_content_id": "library://audiobook/290"}
SONG = {"media_content_type": "music", "media_content_id": "library://track/1514"}


def spoken_calls(hass, node):
    calls: list[bool] = []

    @callback
    def handler(call: ServiceCall) -> None:
        calls.append(call.data["active"])

    hass.services.async_register("esphome", f"{node}_set_spoken_audio", handler)
    return calls


def test_is_spoken():
    assert is_spoken(State("media_player.x", "playing", BOOK))
    assert is_spoken(State("media_player.x", "playing", {"media_content_id": "audiobookshelf--a://podcast_episode/9"}))
    assert is_spoken(State("media_player.x", "buffering", {"media_content_type": "podcast"}))
    assert not is_spoken(State("media_player.x", "paused", BOOK))
    assert not is_spoken(State("media_player.x", "playing", SONG))
    assert not is_spoken(None)


async def test_book_hides_visuals_music_brings_them_back(hass, echoes, setup_integration):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    calls = spoken_calls(hass, "echo_kitchen")
    player = ma_player(hass, None, "kitchen-ma", "Echo Kitchen")
    await setup_integration()
    await hass.async_block_till_done()
    assert calls == [False]

    hass.states.async_set(player, "playing", BOOK)
    await hass.async_block_till_done()
    assert calls == [False, True]

    # Position updates while reading change nothing.
    hass.states.async_set(player, "playing", {**BOOK, "media_position": 12})
    await hass.async_block_till_done()
    assert calls == [False, True]

    hass.states.async_set(player, "playing", SONG)
    await hass.async_block_till_done()
    assert calls == [False, True, False]

    # The Echo drops the hold when it loses Home Assistant; it is sent again.
    hass.states.async_set(player, "playing", BOOK)
    await hass.async_block_till_done()
    hass.states.async_set(echo.room_entity, "unavailable")
    await hass.async_block_till_done()
    hass.states.async_set(echo.room_entity, "Kitchen")
    await hass.async_block_till_done()
    assert calls == [False, True, False, True, True]


async def test_switch_turns_it_off(hass, echoes, setup_integration):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    calls = spoken_calls(hass, "echo_kitchen")
    player = ma_player(hass, None, "kitchen-ma", "Echo Kitchen", state="playing")
    hass.states.async_set(player, "playing", BOOK)
    await setup_integration()
    await hass.async_block_till_done()
    assert calls == [True]

    switch = next(
        e.entity_id for e in er.async_entries_for_device(er.async_get(hass), echo.device_id)
        if e.domain == "switch" and e.unique_id.endswith("-audiobook_visuals_off")
    )
    assert hass.states.get(switch).state == "on"
    assert hass.states.get(switch).name.endswith("Music visuals off for audiobooks")
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await hass.async_block_till_done()
    assert calls == [True, False]


async def test_old_firmware_is_left_alone(hass, echoes, setup_integration):
    await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    player = ma_player(hass, None, "kitchen-ma", "Echo Kitchen")
    await setup_integration()
    hass.states.async_set(player, "playing", BOOK)
    await hass.async_block_till_done()  # no set_spoken_audio action: nothing to call, nothing raised
