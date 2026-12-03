"""Music follows you: Music Assistant playback moves after a person's room
sensor once it has settled, shares the music when someone stays behind, and
never moves into Do not disturb."""

from __future__ import annotations

from datetime import timedelta

import pytest

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.libreecho.const import (
    CONF_LOCATION_ENTITY,
    DOMAIN,
    SUBENTRY_MUSIC_FOLLOW,
)
from custom_components.libreecho.music_follow import DWELL_SECONDS, EVENT_FOLLOWED

AUSTIN = "sensor.austin_phone_area"
SAM = "sensor.sam_phone_area"


@pytest.fixture
async def house(hass: HomeAssistant, echoes):
    areas = ar.async_get(hass)
    kitchen = areas.async_create("Kitchen")
    lounge = areas.async_create("Lounge")
    bedroom = areas.async_create("Bedroom")
    calls: list[tuple[str, dict]] = []

    @callback
    def record(call: ServiceCall) -> None:
        calls.append((f"{call.domain}.{call.service}", dict(call.data)))

    hass.services.async_register("music_assistant", "transfer_queue", record)
    hass.services.async_register("media_player", "join", record)
    hass.services.async_register("media_player", "unjoin", record)

    reg = er.async_get(hass)
    ma = MockConfigEntry(domain="music_assistant")
    ma.add_to_hass(hass)
    players = {}
    for area in (kitchen, lounge, bedroom):
        entry = reg.async_get_or_create(
            "media_player", "music_assistant", f"ma-{area.id}", config_entry=ma
        )
        reg.async_update_entity(entry.entity_id, area_id=area.id)
        players[area.name] = entry.entity_id
        hass.states.async_set(entry.entity_id, "idle")

    # The bedroom Echo is in Do not disturb.
    echo = await echoes.add("echo-bedroom", "02:00:00:00:00:09", area_id=bedroom.id)
    esp = hass.config_entries.async_entries("esphome")[0]
    dnd = reg.async_get_or_create(
        "switch", "esphome", "02:00:00:00:00:09/0/switch/Do not disturb",
        config_entry=esp, device_id=echo.device_id,
    )
    hass.states.async_set(dnd.entity_id, "on")

    for sensor in (AUSTIN, SAM):
        hass.states.async_set(sensor, "Kitchen")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="LibreEcho",
        subentries_data=[
            ConfigSubentryData(
                data={CONF_LOCATION_ENTITY: AUSTIN},
                subentry_type=SUBENTRY_MUSIC_FOLLOW,
                title="Austin",
                unique_id=None,
            ),
            ConfigSubentryData(
                data={CONF_LOCATION_ENTITY: SAM},
                subentry_type=SUBENTRY_MUSIC_FOLLOW,
                title="Sam",
                unique_id=None,
            ),
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    CLOCK["offset"] = 0
    return players, calls


async def turn_on(hass, name):
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": f"switch.music_follows_{name}"}, blocking=True
    )


CLOCK = {"offset": 0}


async def settle(hass, seconds=DWELL_SECONDS + 1):
    """Move the timers on; offsets add up, because each fire only reaches timers due by then."""
    await hass.async_block_till_done()  # state changes reach the listener first
    CLOCK["offset"] += seconds
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=CLOCK["offset"]))
    await hass.async_block_till_done()


async def test_off_until_switched_on(hass, house):
    players, calls = house
    assert hass.states.get("switch.music_follows_austin").state == "off"
    hass.states.async_set(players["Kitchen"], "playing")
    hass.states.async_set(AUSTIN, "Lounge")
    hass.states.async_set(SAM, "Lounge")
    await settle(hass)
    assert calls == []


async def test_moves_when_the_room_empties_and_shares_when_someone_stays(hass, house):
    players, calls = house
    events = async_capture_events(hass, EVENT_FOLLOWED)
    await turn_on(hass, "austin")
    hass.states.async_set(players["Kitchen"], "playing")

    # Walking past a room does nothing.
    hass.states.async_set(AUSTIN, "Lounge")
    await settle(hass, 5)
    hass.states.async_set(AUSTIN, "Kitchen")
    await settle(hass)
    assert calls == []

    # Sam is still in the kitchen: transfer, then the kitchen joins the lounge.
    hass.states.async_set(AUSTIN, "Lounge")
    await settle(hass)
    assert calls == [
        ("music_assistant.transfer_queue", {"entity_id": players["Lounge"], "source_player": players["Kitchen"], "auto_play": True}),
        ("media_player.join", {"entity_id": players["Lounge"], "group_members": [players["Kitchen"]]}),
    ]
    assert events[-1].data["shared"] is True
    calls.clear()

    # Sam leaves the kitchen: it drops out of the group.
    hass.states.async_set(SAM, "not_home")
    await settle(hass)
    assert calls == [("media_player.unjoin", {"entity_id": players["Kitchen"]})]


async def test_alone_it_just_moves(hass, house):
    players, calls = house
    hass.states.async_set(SAM, "Lounge")
    await settle(hass)
    await turn_on(hass, "austin")
    hass.states.async_set(players["Kitchen"], "playing")
    hass.states.async_set(AUSTIN, "lounge")  # names match without case
    await settle(hass)
    assert [c[0] for c in calls] == ["music_assistant.transfer_queue"]


async def test_not_into_do_not_disturb_and_not_without_music(hass, house):
    players, calls = house
    await turn_on(hass, "austin")
    hass.states.async_set(AUSTIN, "Lounge")
    await settle(hass)
    assert calls == []  # nothing was playing in the kitchen
    hass.states.async_set(players["Lounge"], "playing")
    hass.states.async_set(AUSTIN, "Bedroom")
    await settle(hass)
    assert calls == []


async def test_switch_survives_a_restart(hass, house):
    await turn_on(hass, "sam")
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("switch.music_follows_sam").state == "on"
    follow = hass.data[DOMAIN]["music_follow"]
    assert [p.enabled for p in follow.people.values()] == [False, True]


async def test_add_a_person(hass, house):
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_MUSIC_FOLLOW), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": " Jo ", CONF_LOCATION_ENTITY: "sensor.jo_watch_area"}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert hass.states.get("switch.music_follows_jo").state == "off"
