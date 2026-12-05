"""Sleep timer: on the Echo when its firmware can, in Home Assistant elsewhere."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import ServiceCall, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent

from custom_components.libreecho import sleep_timer
from custom_components.libreecho.adapters import SLEEP_TIMER, async_get_adapter
from custom_components.libreecho.const import DOMAIN
from custom_components.libreecho.sleep_timer import EVENT_SLEEP

from .test_people import household  # noqa: F401
from .test_plugins import add_satellite
from .test_voice_id import voice_id  # noqa: F401


def echo_sleep_actions(hass, node="echo_kitchen"):
    calls: list = []
    for action in ("sleep_timer", "sleep_timer_cancel"):

        @callback
        def handler(call: ServiceCall, action=action) -> None:
            calls.append((action, dict(call.data)))

        hass.services.async_register("esphome", f"{node}_{action}", handler)
    return calls


def fake_players(hass):
    """media_player services that change the fake player's state like a real one."""
    calls: list = []

    @callback
    def handler(call: ServiceCall) -> None:
        entity = call.data["entity_id"]
        calls.append((call.service, dict(call.data)))
        state = hass.states.get(entity)
        attrs = dict(state.attributes)
        value = state.state
        if call.service == "volume_set":
            attrs["volume_level"] = call.data["volume_level"]
        elif call.service in ("media_pause", "media_stop"):
            value = "paused"
        hass.states.async_set(entity, value, attrs)

    for service in ("volume_set", "media_pause", "media_stop"):
        hass.services.async_register("media_player", service, handler)
    return calls


@pytest.fixture
def fast(monkeypatch):
    # A minute is 0.12 s and a fade step 10 ms.
    monkeypatch.setattr(sleep_timer, "SCALE", 0.002)


async def satellite_with_player(hass):
    sat = await add_satellite(hass, light=False)
    player = er.async_get(hass).async_get_or_create(
        "media_player", "x", "pe-player", device_id=sat.device_id
    )
    hass.states.async_set(
        player.entity_id, "playing",
        {"volume_level": 0.5, "supported_features": MediaPlayerEntityFeature.PAUSE},
    )
    sat.player = player.entity_id
    return sat


async def test_echo_runs_it_on_device_and_the_number_follows(hass, household):
    calls = echo_sleep_actions(hass)
    sensor = er.async_get(hass).async_get_or_create(
        "sensor", "esphome", "02:00:00:00:00:01/0/sensor/Sleep timer",
        device_id=household.echo.device_id,
    )
    hass.states.async_set(sensor.entity_id, "0")
    adapter = async_get_adapter(hass, household.echo.device_id)
    assert adapter.can(SLEEP_TIMER)

    await hass.services.async_call(
        DOMAIN, "sleep_timer", {"device_id": household.echo.device_id, "minutes": 30}, blocking=True
    )
    assert calls == [("sleep_timer", {"minutes": 30, "fade_seconds": 120})]

    hass.states.async_set(sensor.entity_id, "30")
    await hass.async_block_till_done()
    number = next(
        e.entity_id for e in er.async_entries_for_device(er.async_get(hass), household.echo.device_id)
        if e.domain == "number" and e.unique_id.endswith("-sleep_timer")
    )
    assert hass.states.get(number).state == "30.0"

    await hass.services.async_call("number", "set_value", {"entity_id": number, "value": 0}, blocking=True)
    assert calls[-1] == ("sleep_timer_cancel", {})
    await hass.services.async_call("number", "set_value", {"entity_id": number, "value": 45}, blocking=True)
    assert calls[-1] == ("sleep_timer", {"minutes": 45, "fade_seconds": 120})


async def test_satellite_fades_pauses_and_puts_the_volume_back(hass, household, fast):
    sat = await satellite_with_player(hass)
    players = fake_players(hass)
    events = []
    hass.bus.async_listen(EVENT_SLEEP, lambda e: events.append(e.data))
    await hass.services.async_call(
        DOMAIN, "sleep_timer",
        {"device_id": sat.device_id, "minutes": 1, "fade_seconds": 30},
        blocking=True,
    )
    timers = hass.data[DOMAIN]["sleep"]
    assert timers.minutes_left(async_get_adapter(hass, sat.device_id)) == 1
    for _ in range(100):
        await asyncio.sleep(0.01)
        if events:
            break
    await hass.async_block_till_done()
    assert events == [{"device_id": sat.device_id, "type": "finished"}]
    volumes = [d["volume_level"] for s, d in players if s == "volume_set"]
    fade = volumes[:-1]
    assert fade[0] == pytest.approx(0.5, abs=0.05) and fade[-1] == 0.0
    assert fade == sorted(fade, reverse=True), "the volume only falls"
    assert volumes[-1] == 0.5, "the volume comes back after the pause"
    assert ("media_pause", {"entity_id": sat.player}) in players
    assert hass.states.get(sat.player).state == "paused"
    assert timers.minutes_left(async_get_adapter(hass, sat.device_id)) == 0


async def test_cancel_during_the_fade_restores(hass, household, fast, monkeypatch):
    monkeypatch.setattr(sleep_timer, "SCALE", 0.02)  # 1 min = 1.2 s, fade 30 s = 0.6 s
    sat = await satellite_with_player(hass)
    players = fake_players(hass)
    events = []
    hass.bus.async_listen(EVENT_SLEEP, lambda e: events.append(e.data))
    adapter = async_get_adapter(hass, sat.device_id)
    timers = hass.data[DOMAIN]["sleep"]
    await timers.async_start(adapter, 1, 30)
    await asyncio.sleep(0.8)  # into the fade (0.6 s to 1.2 s)
    assert any(s == "volume_set" for s, _ in players)
    assert await timers.async_cancel(adapter) is True
    await hass.async_block_till_done()
    assert players[-1] == ("volume_set", {"entity_id": sat.player, "volume_level": 0.5})
    assert not any(s == "media_pause" for s, _ in players)
    assert events == [{"device_id": sat.device_id, "type": "cancelled"}]
    assert await timers.async_cancel(adapter) is False


async def test_intents_set_and_cancel_on_the_asking_device(hass, household):
    calls = echo_sleep_actions(hass)
    response = await intent.async_handle(
        hass, "test", "LibreEchoSleepTimer", {"minutes": {"value": 90}},
        device_id=household.echo.device_id,
    )
    assert "1 hour and 30 minutes" in response.speech["plain"]["speech"]
    assert calls == [("sleep_timer", {"minutes": 90, "fade_seconds": 120})]
    response = await intent.async_handle(
        hass, "test", "LibreEchoSleepTimerCancel", {}, device_id=household.echo.device_id
    )
    assert calls[-1] == ("sleep_timer_cancel", {})


async def test_out_of_range_is_refused(hass, household):
    echo_sleep_actions(hass)
    with pytest.raises(Exception):
        await hass.services.async_call(
            DOMAIN, "sleep_timer", {"device_id": household.echo.device_id, "minutes": 0}, blocking=True
        )
    with pytest.raises(Exception):
        await hass.services.async_call(
            DOMAIN, "sleep_timer",
            {"device_id": household.echo.device_id, "minutes": 10, "fade_seconds": 601},
            blocking=True,
        )
