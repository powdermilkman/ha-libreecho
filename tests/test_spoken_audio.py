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
    assert is_spoken(State("media_player.x", "playing", {"media_content_id": "spotify:episode:4rOoJ6Egrf8K2IrywzwOMk"}))
    assert is_spoken(State("media_player.x", "playing", {"app_name": "Audible"}))
    assert is_spoken(State("media_player.x", "playing", {"app_name": "Pocket Casts"}))
    assert is_spoken(State("media_player.x", "playing", {"media_content_id": "https://feeds.example.com/podcasts/ep12.mp3"}))
    assert not is_spoken(State("media_player.x", "playing", {"media_content_type": "episode", "app_name": "Plex"}))
    assert not is_spoken(State("media_player.x", "playing", {"media_title": "Podcast", "media_content_id": "spotify:track:1"}))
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


def media_calls(hass):
    """media_player pause/play that change the fake player's state like a real one."""
    calls: list = []

    @callback
    def handler(call: ServiceCall) -> None:
        entity = call.data["entity_id"]
        calls.append((call.service, entity))
        state = hass.states.get(entity)
        new = {"media_pause": "paused", "media_play": "playing", "media_stop": "idle"}.get(call.service)
        if new and state is not None:
            hass.states.async_set(entity, new, dict(state.attributes))

    for service in ("media_pause", "media_play", "media_stop", "play_media"):
        hass.services.async_register("media_player", service, handler)
    return calls


async def kitchen_reading(hass, echoes, setup_integration):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    spoken_calls(hass, "echo_kitchen")
    sat = er.async_get(hass).async_get_or_create(
        "assist_satellite", "esphome", "02:00:00:00:00:01/0/assist_satellite/Assist satellite",
        device_id=echo.device_id,
    ).entity_id
    hass.states.async_set(sat, "idle")
    player = ma_player(hass, None, "kitchen-ma", "Echo Kitchen")
    hass.states.async_set(player, "playing", BOOK)
    calls = media_calls(hass)
    await setup_integration()
    await hass.async_block_till_done()
    return echo, sat, player, calls


async def request(hass, sat, during=None):
    for state in ("listening", "processing", "responding"):
        hass.states.async_set(sat, state)
        await hass.async_block_till_done()
        if state == "processing" and during:
            await during()
    hass.states.async_set(sat, "idle")
    await hass.async_block_till_done()


async def test_book_pauses_while_listening_and_resumes(hass, echoes, setup_integration):
    _echo, sat, player, calls = await kitchen_reading(hass, echoes, setup_integration)
    hass.states.async_set(sat, "listening")
    await hass.async_block_till_done()
    assert calls == [("media_pause", player)]
    assert hass.states.get(player).state == "paused"
    for state in ("processing", "responding", "listening", "processing", "responding", "idle"):  # a follow-up too
        hass.states.async_set(sat, state)
        await hass.async_block_till_done()
    assert calls == [("media_pause", player), ("media_play", player)]
    assert hass.states.get(player).state == "playing"


async def test_left_alone_when_the_request_changed_playback(hass, echoes, setup_integration):
    _echo, sat, player, calls = await kitchen_reading(hass, echoes, setup_integration)

    async def stop_it():
        await hass.services.async_call("media_player", "media_stop", {"entity_id": player}, blocking=True)

    await request(hass, sat, stop_it)
    assert calls == [("media_pause", player), ("media_stop", player)]

    # "Pause the book" while already paused for the request: stays paused.
    hass.states.async_set(player, "playing", BOOK)
    await hass.async_block_till_done()
    calls.clear()

    async def pause_it():
        await hass.services.async_call("media_player", "media_pause", {"entity_id": player}, blocking=True)

    await request(hass, sat, pause_it)
    assert calls == [("media_pause", player), ("media_pause", player)]
    assert hass.states.get(player).state == "paused"


async def test_music_does_not_pause_and_switch_turns_it_off(hass, echoes, setup_integration):
    echo, sat, player, calls = await kitchen_reading(hass, echoes, setup_integration)
    hass.states.async_set(player, "playing", SONG)
    await request(hass, sat)
    assert calls == []

    hass.states.async_set(player, "playing", BOOK)
    switch = next(
        e.entity_id for e in er.async_entries_for_device(er.async_get(hass), echo.device_id)
        if e.domain == "switch" and e.unique_id.endswith("-pause_books_listening")
    )
    assert hass.states.get(switch).name.endswith("Pause audiobooks while listening")
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await request(hass, sat)
    assert calls == []


async def test_podcast_url_on_the_echos_own_player(hass, echoes, setup_integration):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    calls = spoken_calls(hass, "echo_kitchen")
    own = er.async_get(hass).async_get_or_create(
        "media_player", "esphome", "02:00:00:00:00:01/0/media_player/Media player", device_id=echo.device_id
    ).entity_id
    hass.states.async_set(own, "idle")
    await setup_integration()
    await hass.async_block_till_done()
    hass.states.async_set(own, "playing", {"media_content_id": "https://feeds.example.com/podcast/ep12.mp3"})
    await hass.async_block_till_done()
    assert calls == [False, True]


async def test_resumes_when_music_assistant_reports_idle_after_the_pause(hass, echoes, setup_integration):
    # Music Assistant's Sendspin player goes "idle", not "paused", when paused.
    _echo, sat, player, calls = await kitchen_reading(hass, echoes, setup_integration)

    @callback
    def pause_to_idle(call: ServiceCall) -> None:
        calls.append((call.service, call.data["entity_id"]))
        hass.states.async_set(player, "idle", dict(hass.states.get(player).attributes))

    hass.services.async_register("media_player", "media_pause", pause_to_idle)
    await request(hass, sat)
    assert calls == [("media_pause", player), ("media_play", player)]
    assert hass.states.get(player).state == "playing"


async def test_not_resumed_when_something_else_was_loaded(hass, echoes, setup_integration):
    _echo, sat, player, calls = await kitchen_reading(hass, echoes, setup_integration)

    async def other_book():
        # Loaded by Music Assistant itself, so no media_player call is seen.
        hass.states.async_set(player, "idle", {**BOOK, "media_content_id": "library://audiobook/7"})

    await request(hass, sat, other_book)
    assert calls == [("media_pause", player)]


async def test_book_pauses_for_an_announcement_and_resumes(hass, echoes, setup_integration):
    """An inbox read-out goes straight to "responding": the book waits for it."""
    _echo, sat, player, calls = await kitchen_reading(hass, echoes, setup_integration)
    hass.states.async_set(sat, "responding")
    await hass.async_block_till_done()
    assert calls == [("media_pause", player)]
    hass.states.async_set(sat, "idle")
    await hass.async_block_till_done()
    assert calls == [("media_pause", player), ("media_play", player)]
    assert hass.states.get(player).state == "playing"
