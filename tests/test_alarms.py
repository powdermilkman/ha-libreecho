"""Wake-up alarms: on the Echo (firmware keys 250-259), or run by Home Assistant elsewhere."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from homeassistant.core import ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from homeassistant.util import dt as dt_util

from custom_components.libreecho import alarms as alarms_mod
from custom_components.libreecho import wake as wake_mod
from custom_components.libreecho.alarm_intents import (
    INTENT_CANCEL_ALARM,
    INTENT_LIST_ALARMS,
    INTENT_SET_ALARM,
    INTENT_SNOOZE_ALARM,
    INTENT_STOP_ALARM,
    parse_time,
)
from custom_components.libreecho.alarms import (
    EVENT_ALARM,
    Alarm,
    days_from_echo,
    echo_days,
    parse_days,
    parse_echo_list,
)
from custom_components.libreecho.const import DOMAIN

from .test_people import ask, household  # noqa: F401
from .test_plugins import add_satellite
from .test_voice_id import voice_id  # noqa: F401

MAC = "02:00:00:00:00:01"


class EchoAlarms:
    """The alarm side of a fake Echo: its actions, list sensor, event and buttons."""

    def __init__(self, hass, device_id, node="echo_kitchen") -> None:
        self.hass = hass
        self.calls: list = []
        self.next_id = 1
        self.items: dict[int, str] = {}  # id -> list entry
        reg = er.async_get(hass)
        self.sensor = reg.async_get_or_create(
            "sensor", "esphome", f"{MAC}/0/text_sensor/Alarms", device_id=device_id
        ).entity_id
        self.event = reg.async_get_or_create("event", "esphome", f"{MAC}/0/event/Alarm", device_id=device_id).entity_id
        self.snooze = reg.async_get_or_create(
            "button", "esphome", f"{MAC}/0/button/Snooze alarm", device_id=device_id
        ).entity_id
        self.stop = reg.async_get_or_create(
            "button", "esphome", f"{MAC}/0/button/Stop alarms and timers", device_id=device_id
        ).entity_id
        self.publish()
        for action in ("set_alarm", "cancel_alarm", "alarm_music"):

            @callback
            def handler(call: ServiceCall, action=action) -> None:
                self.calls.append((action, dict(call.data)))
                if action == "set_alarm":
                    d = call.data
                    hour, minute = d["hour"], d["minute"]
                    if d["epoch"]:
                        at = dt_util.as_local(dt_util.utc_from_timestamp(d["epoch"]))
                        hour, minute = at.hour, at.minute
                    self.items[self.next_id] = f"{self.next_id}:{hour:02d}{minute:02d}:{d['days']:x}:{d['sound'][0]}:p:{d['tag']}"
                    self.next_id += 1
                    self.publish()
                elif action == "cancel_alarm":
                    self.items.pop(call.data["id"], None)
                    self.publish()

            hass.services.async_register("esphome", f"{node}_{action}", handler)

        @callback
        def press(call: ServiceCall) -> None:
            self.calls.append(("press", call.data["entity_id"]))

        hass.services.async_register("button", "press", press)

    def publish(self) -> None:
        self.hass.states.async_set(self.sensor, ";".join(self.items.values()))

    def set_state(self, tag: str, state: str) -> None:
        for key, text in self.items.items():
            parts = text.split(":")
            if parts[5] == tag:
                parts[4] = state
                self.items[key] = ":".join(parts)
        self.publish()

    def fire(self, kind: str) -> None:
        self.hass.states.async_set(self.event, dt_util.utcnow().isoformat(), {"event_type": kind})


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(alarms_mod, "SCALE", 0.001)
    monkeypatch.setattr(wake_mod, "SCALE", 0.001)


@pytest.fixture
async def echo(hass, household):  # noqa: F811
    fake = EchoAlarms(hass, household.echo.device_id)
    alarms = hass.data[DOMAIN]["alarms"]
    alarms._watch()
    return fake


def manager(hass):
    return hass.data[DOMAIN]["alarms"]


def events(hass):
    seen: list = []
    hass.bus.async_listen(EVENT_ALARM, lambda e: seen.append(dict(e.data)))
    return seen


# -- parsing --------------------------------------------------------------


def test_days_and_times_parse():
    assert parse_days("weekdays") == [0, 1, 2, 3, 4]
    assert parse_days("every day") == list(range(7))
    assert parse_days("mon, wed and friday") == [0, 2, 4]
    assert parse_days("thursdays") == [3]
    assert parse_days("") == []
    with pytest.raises(HomeAssistantError):
        parse_days("someday")
    assert echo_days([0, 6]) == 0b0000011  # Monday is bit 1, Sunday bit 0
    assert days_from_echo(0x3E) == [0, 1, 2, 3, 4]
    assert parse_time("7") == (7, 0)
    assert parse_time("7:30 pm") == (19, 30)
    assert parse_time("12am") == (0, 0)
    assert parse_time("06:05") == (6, 5)
    assert parse_time("noon") == (12, 0)
    with pytest.raises(HomeAssistantError):
        parse_time("25:00")
    listed = parse_echo_list("3:0730:3e:m:r:abc123;4:2200:0:b:p:")
    assert [(a.id, a.hour, a.minute, a.days, a.sound, a.state, a.tag) for a in listed] == [
        (3, 7, 30, [0, 1, 2, 3, 4], "music", "ringing", "abc123"),
        (4, 22, 0, [], "beep", "pending", ""),
    ]
    assert parse_echo_list("unknown") is None
    assert parse_echo_list("") == []


# -- on the Echo -------------------------------------------------------------


async def test_set_by_action_goes_to_the_echo_and_is_listed(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    reply = await hass.services.async_call(
        DOMAIN, "set_alarm",
        {"device_id": device_id, "time": "06:45", "days": ["mon", "tue", "wed", "thu", "fri"],
         "label": "Work", "sound": "music", "person": "person.austin"},
        blocking=True, return_response=True,
    )
    tag = reply["tag"]
    assert echo.calls == [("set_alarm", {
        "epoch": 0, "hour": 6, "minute": 45, "days": 0x3E, "sound": "music", "tag": tag, "label": "Work",
    })]
    [row] = manager(hass).listing()
    assert row["tag"] == tag and row["owner_name"] == "Austin" and row["state"] == "pending"
    assert row["on_echo"] and row["next"]

    # An alarm set on the Echo itself is listed too, and can be deleted.
    echo.items[9] = "9:2130:0:a:p:"
    echo.publish()
    rows = manager(hass).listing()
    assert {r["tag"] for r in rows} == {tag, ""}
    await manager(hass).async_cancel(device_id=device_id, echo_id=9)
    assert echo.calls[-1] == ("cancel_alarm", {"id": 9})

    # Deleted on the Echo: forgotten here once the settle time is over.
    echo.items.clear()
    echo.publish()
    await manager(hass).async_tick(dt_util.utcnow() + timedelta(minutes=2))
    assert tag not in manager(hass).alarms


async def test_one_off_and_nap_use_epoch(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    at = dt_util.now() + timedelta(hours=3)
    alarm = await manager(hass).async_set(device_id, at=at, kind="nap", label="Nap")
    name, data = echo.calls[-1]
    assert name == "set_alarm" and data["epoch"] == int(at.replace(microsecond=0).timestamp()) and data["days"] == 0
    assert alarm.at and not alarm.repeats


async def test_skip_next_takes_it_off_then_puts_it_back(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    soon = dt_util.now() + timedelta(minutes=10)
    alarm = await manager(hass).async_set(device_id, hour=soon.hour, minute=soon.minute, days=list(range(7)))
    due = await manager(hass).async_skip(alarm.tag)
    assert due.hour == soon.hour and due.minute == soon.minute
    [row] = manager(hass).listing()
    assert row["skip"] == "skipped"
    # Within 20 minutes of it: taken off the Echo.
    assert echo.calls[-1][0] == "cancel_alarm"
    assert alarm.suspended
    # Once that time has passed it goes back for tomorrow.
    await manager(hass).async_tick(dt_util.utcnow() + timedelta(minutes=12))
    assert echo.calls[-1][0] == "set_alarm" and echo.calls[-1][1]["tag"] == alarm.tag
    assert alarm.suspended is None and alarm.skip_date is None


async def test_away_pause(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    hass.states.async_set("person.austin", "not_home")
    soon = dt_util.now() + timedelta(minutes=10)
    people = hass.data[DOMAIN]["people"]
    owner = people.find("Austin").id
    alarm = await manager(hass).async_set(device_id, hour=soon.hour, minute=soon.minute, days=list(range(7)), owner=owner)
    await manager(hass).async_tick()
    assert echo.calls[-1][0] == "cancel_alarm" and alarm.suspended
    # Someone else's (no owner) alarm still rings while Austin is away, as
    # long as anyone is home.
    hass.states.async_set("person.enrie", "home")
    other = await manager(hass).async_set(device_id, hour=soon.hour, minute=soon.minute, days=list(range(7)))
    await manager(hass).async_tick()
    assert other.suspended is None


async def test_music_alarm_starts_music_and_tells_the_echo(hass, echo, fast):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    player = er.async_get(hass).async_get_or_create(
        "media_player", "music_assistant", "ma-kitchen", device_id=device_id
    ).entity_id
    hass.states.async_set(player, "idle")
    played: list = []

    @callback
    def play_media(call: ServiceCall) -> None:
        played.append(dict(call.data))
        hass.states.async_set(player, "playing")

    paused: list = []
    hass.services.async_register("music_assistant", "play_media", play_media)
    hass.services.async_register("media_player", "media_pause", lambda c: paused.append(c.data["entity_id"]))
    seen = events(hass)
    alarm = await manager(hass).async_set(device_id, hour=7, minute=0, days=[0], sound="music", media="Morning")
    echo.set_state(alarm.tag, "r")
    echo.fire("ringing")
    await hass.async_block_till_done()
    for _ in range(50):
        if any(c[0] == "alarm_music" for c in echo.calls):
            break
        await asyncio.sleep(0.01)
    assert played == [{"entity_id": player, "media_id": "Morning", "enqueue": "replace"}]
    assert ("alarm_music", {"playing": True}) in echo.calls
    echo.set_state(alarm.tag, "p")
    echo.fire("stopped")
    for _ in range(50):
        if paused:
            break
        await asyncio.sleep(0.01)
    assert paused == [player]
    await hass.async_block_till_done()
    assert [e["type"] for e in seen] == ["ringing", "stopped"]
    assert seen[0]["tag"] == alarm.tag and seen[0]["kind"] == "alarm"


async def test_music_alarm_without_music_falls_back(hass, echo, fast):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    alarm = await manager(hass).async_set(device_id, hour=7, minute=0, days=[0], sound="music")
    echo.set_state(alarm.tag, "r")
    echo.fire("ringing")
    for _ in range(50):
        if any(c[0] == "alarm_music" for c in echo.calls):
            break
        await asyncio.sleep(0.01)
    assert ("alarm_music", {"playing": False}) in echo.calls


async def test_missed_alarm_tells_the_owner(hass, echo, fast):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    sent: list = []
    hass.services.async_register("notify", "mobile_app_pixel", lambda c: sent.append(dict(c.data)))
    owner = hass.data[DOMAIN]["people"].find("Austin").id
    manager(hass).people[owner] = {"notify": "notify.mobile_app_pixel"}
    alarm = await manager(hass).async_set(device_id, hour=7, minute=0, days=[0], owner=owner)
    echo.set_state(alarm.tag, "r")
    echo.fire("ringing")
    await asyncio.sleep(0.02)
    echo.set_state(alarm.tag, "p")
    echo.fire("missed")
    for _ in range(50):
        if sent:
            break
        await asyncio.sleep(0.01)
    assert sent and sent[0]["title"] == "Missed alarm" and "7 AM" in sent[0]["message"]


async def test_snooze_and_stop_press_the_echo_buttons(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    alarm = await manager(hass).async_set(device_id, hour=7, minute=0, days=[0])
    echo.set_state(alarm.tag, "r")
    response = await intent.async_handle(hass, "test", INTENT_SNOOZE_ALARM, {}, device_id=device_id)
    assert response.speech["plain"]["speech"] == "Snoozed for 9 minutes."
    assert echo.calls[-1] == ("press", echo.snooze)
    response = await intent.async_handle(hass, "test", INTENT_STOP_ALARM, {}, device_id=device_id)
    assert echo.calls[-1] == ("press", echo.stop)


# -- by voice -------------------------------------------------------------------


async def test_voice_alarm_belongs_to_the_speaker(hass, echo, household):  # noqa: F811
    device_id = household.echo.device_id
    await ask(hass, "wake me up", household, 1000)
    response = await intent.async_handle(
        hass, "test", INTENT_SET_ALARM, {"time": {"value": "6:30"}, "days": {"value": "weekdays"}},
        device_id=device_id,
    )
    assert response.speech["plain"]["speech"] == "Alarm set for 6:30 AM on weekdays."
    [alarm] = manager(hass).alarms.values()
    assert alarm.owner == household.person.id and alarm.days == [0, 1, 2, 3, 4]

    response = await intent.async_handle(hass, "test", INTENT_LIST_ALARMS, {}, device_id=device_id)
    assert response.speech["plain"]["speech"] == "There is 1 alarm: 6:30 AM on weekdays for Austin."

    response = await intent.async_handle(
        hass, "test", INTENT_CANCEL_ALARM, {"skip_next": {"value": True}}, device_id=device_id
    )
    assert response.speech["plain"]["speech"].startswith("OK, I'll skip the 6:30 AM on ")
    assert alarm.skip_date

    response = await intent.async_handle(hass, "test", INTENT_SET_ALARM, {"in_minutes": {"value": 20}}, device_id=device_id)
    assert response.speech["plain"]["speech"] == "OK, I'll wake you in 20 minutes."
    response = await intent.async_handle(
        hass, "test", INTENT_CANCEL_ALARM, {"time": {"value": "06:30"}}, device_id=device_id
    )
    assert response.speech["plain"]["speech"] == "Cancelled the 6:30 AM on weekdays alarm."
    assert [a.kind for a in manager(hass).alarms.values()] == ["nap"]


async def test_voice_alarm_in_another_room(hass, echo, household):  # noqa: F811
    sat = await add_satellite(hass, "Bedroom PE", light=False)
    area = ar.async_get(hass).async_create("Bedroom")
    dr.async_get(hass).async_update_device(sat.device_id, area_id=area.id)
    response = await intent.async_handle(
        hass, "test", INTENT_SET_ALARM, {"time": {"value": "07:00"}, "room": {"value": "bedroom"}},
        device_id=household.echo.device_id,
    )
    assert response.speech["plain"]["speech"].endswith("in the Bedroom.")
    [alarm] = manager(hass).alarms.values()
    assert alarm.device_id == sat.device_id and alarm.at


# -- run by Home Assistant -------------------------------------------------------


async def test_satellite_alarm_rings_snoozes_and_is_missed(hass, household, fast):  # noqa: F811
    sat = await add_satellite(hass, light=False)
    seen = events(hass)
    alarms = manager(hass)
    alarms.ring_url = "http://ha.local/alarm.wav"
    now = dt_util.utcnow()
    alarm = await alarms.async_set(sat.device_id, at=dt_util.now() + timedelta(minutes=1), label="Tea")
    await alarms.async_tick(now + timedelta(minutes=1, seconds=1))
    await asyncio.sleep(0.01)
    assert alarms.ringing_here(sat.device_id)
    # No media player: it says the time instead of playing the ring.
    assert sat.calls and sat.calls[0][0] == "assist_satellite.announce"
    assert "Time to wake up. Tea." in sat.calls[0][1]["message"]
    assert alarm.tag not in alarms.alarms  # one-off: gone once it rang
    response = await intent.async_handle(hass, "test", INTENT_SNOOZE_ALARM, {"minutes": {"value": 1}}, device_id=sat.device_id)
    assert response.speech["plain"]["speech"] == "Snoozed for 1 minutes."
    for _ in range(200):
        if [e["type"] for e in seen].count("ringing") == 2:
            break
        await asyncio.sleep(0.01)
    for _ in range(200):
        if "missed" in [e["type"] for e in seen]:
            break
        await asyncio.sleep(0.01)
    assert [e["type"] for e in seen] == ["ringing", "snoozed", "ringing", "missed"]
    assert not alarms.ringing_here(sat.device_id)


async def test_satellite_repeating_alarm_respects_skip(hass, household, fast):  # noqa: F811
    sat = await add_satellite(hass, light=False)
    seen = events(hass)
    alarms = manager(hass)
    soon = dt_util.now() + timedelta(minutes=5)
    alarm = await alarms.async_set(sat.device_id, hour=soon.hour, minute=soon.minute, days=list(range(7)))
    await alarms.async_skip(alarm.tag)
    await alarms.async_tick(dt_util.utcnow() + timedelta(minutes=5, seconds=1))
    assert not alarms.ringing_here(sat.device_id) and "ringing" not in [e["type"] for e in seen]
    assert alarm.skip_date is None  # used up
    later = dt_util.utcnow() + timedelta(minutes=6)
    assert alarms.next_due(alarm, later).date() == (soon + timedelta(days=1)).date()


# -- calendar alarms -----------------------------------------------------------------


async def test_calendar_rule_follows_the_event(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    hass.states.async_set("calendar.work", "off")
    start = (dt_util.now() + timedelta(hours=20)).replace(second=0, microsecond=0)
    agenda = [{"summary": "Early shift", "start": start.isoformat(), "end": (start + timedelta(hours=8)).isoformat()},
              {"summary": "Dentist", "start": (start + timedelta(hours=2)).isoformat(), "end": start.isoformat()}]

    async def get_events(call: ServiceCall):
        return {"calendar.work": {"events": list(agenda)}}

    hass.services.async_register("calendar", "get_events", get_events, supports_response=SupportsResponse.ONLY)
    alarms = manager(hass)
    await alarms.async_save_rule({"calendar": "calendar.work", "words": "shift", "offset_minutes": 90,
                                  "device_id": device_id, "owner": None, "sound": "auto", "lights": "off",
                                  "make_sure_up": False, "enabled": True})
    [alarm] = alarms.alarms.values()
    assert alarm.kind == "calendar" and alarm.label == "Early shift"
    assert dt_util.parse_datetime(alarm.at) == dt_util.as_utc(start - timedelta(minutes=90))
    first_tag = alarm.tag
    # The shift moves an hour later: the alarm moves with it.
    agenda[0]["start"] = (start + timedelta(hours=1)).isoformat()
    alarms._calendar_at = None
    await alarms.async_tick()
    [moved] = alarms.alarms.values()
    assert moved.tag != first_tag
    assert dt_util.parse_datetime(moved.at) == dt_util.as_utc(start - timedelta(minutes=30))
    assert ("cancel_alarm", {"id": 1}) in echo.calls


# -- the wake routine ------------------------------------------------------------------


async def test_make_sure_up_rings_again_where_they_are(hass, echo, household, fast):  # noqa: F811
    device_id = household.echo.device_id
    alarms = manager(hass)
    kitchen = ar.async_get(hass).async_create("Kitchen")
    office = ar.async_get(hass).async_create("Office")
    dr.async_get(hass).async_update_device(device_id, area_id=kitchen.id)
    sat = await add_satellite(hass, "Office PE", light=False)
    dr.async_get(hass).async_update_device(sat.device_id, area_id=office.id)
    owner = household.person.id
    hass.states.async_set("sensor.pixel_area", "Kitchen")
    alarms.people[owner] = {"room_sensor": "sensor.pixel_area"}
    alarms.options["make_sure_up_minutes"] = 2
    seen = events(hass)
    alarm = await alarms.async_set(device_id, hour=7, minute=0, days=[0], owner=owner, make_sure_up=True)
    echo.set_state(alarm.tag, "r")
    echo.fire("ringing")
    await asyncio.sleep(0.01)
    echo.set_state(alarm.tag, "p")
    echo.fire("stopped")
    await asyncio.sleep(0.01)
    # They walk to the office with their phone... then back to bed before the watch ends? No:
    # nobody moves, so it rings again in the room their phone is in.
    hass.states.async_set("sensor.pixel_area", "Office")  # same room as before would not count
    await asyncio.sleep(0.01)
    assert [e["type"] for e in seen][-1] == "up"

    # Next time: no movement at all, so it rings again (on the Echo, where they are).
    hass.states.async_set("sensor.pixel_area", "Kitchen")
    echo.set_state(alarm.tag, "r")
    echo.fire("ringing")
    await asyncio.sleep(0.01)
    echo.set_state(alarm.tag, "p")
    echo.fire("stopped")
    for _ in range(300):
        if any(e["type"] == "not_up" for e in seen):
            break
        await asyncio.sleep(0.01)
    not_up = next(e for e in seen if e["type"] == "not_up")
    assert not_up["rering"] == 1 and not_up["rering_device_id"] == device_id
    await hass.async_block_till_done()
    rering = [a for a in alarms.alarms.values() if a.label == "Make sure I'm up"]
    assert rering and rering[0].device_id == device_id and rering[0].make_sure_up


async def test_briefing_after_the_alarm_is_stopped(hass, echo, household, fast):  # noqa: F811
    device_id = household.echo.device_id
    alarms = manager(hass)
    said: list = []
    hass.services.async_register("esphome", "echo_kitchen_announce", lambda c: said.append(c.data["text"]))
    owner = household.person.id
    alarms.people[owner] = {"briefing": True, "prompt": "Tell {name} the weather."}
    alarm = await alarms.async_set(device_id, hour=7, minute=0, days=[0], owner=owner)
    echo.set_state(alarm.tag, "r")
    echo.fire("ringing")
    await asyncio.sleep(0.01)
    echo.set_state(alarm.tag, "p")
    echo.fire("stopped")
    for _ in range(100):
        if said:
            break
        await asyncio.sleep(0.01)
    assert said == ["ok"]
    assert household.agent.inputs[-1].text.startswith("Tell Austin the weather.")
    assert household.agent.inputs[-1].device_id == device_id


async def test_sunrise_and_blink_lights(hass, echo, household, fast):  # noqa: F811
    device_id = household.echo.device_id
    bedroom = ar.async_get(hass).async_create("Bedroom")
    dr.async_get(hass).async_update_device(device_id, area_id=bedroom.id)
    lamp = er.async_get(hass).async_get_or_create("light", "x", "lamp")
    er.async_get(hass).async_update_entity(lamp.entity_id, area_id=bedroom.id)
    hass.states.async_set(lamp.entity_id, "off", {"supported_color_modes": ["color_temp"]})
    calls: list = []

    @callback
    def turn_on(call: ServiceCall) -> None:
        calls.append(dict(call.data))
        if "brightness_pct" in call.data:
            hass.states.async_set(
                lamp.entity_id, "on",
                {"supported_color_modes": ["color_temp"], "brightness": round(call.data["brightness_pct"] * 255 / 100)},
            )

    hass.services.async_register("light", "turn_on", turn_on)
    alarms = manager(hass)
    soon = dt_util.now() + timedelta(minutes=10)
    alarm = await alarms.async_set(device_id, hour=soon.hour, minute=soon.minute, days=list(range(7)), lights="sunrise")
    await alarms.async_tick()
    for _ in range(300):
        if len(calls) >= wake_mod.SUNRISE_STEPS:
            break
        await asyncio.sleep(0.01)
    assert calls[0]["brightness_pct"] == 1 and calls[0]["color_temp_kelvin"] == 2000
    assert calls[wake_mod.SUNRISE_STEPS - 1]["brightness_pct"] == 100

    calls.clear()
    await alarms.async_update(alarm.tag, lights="blink")
    echo.set_state(alarm.tag, "r")
    echo.fire("ringing")
    for _ in range(100):
        if len(calls) >= 2:
            break
        await asyncio.sleep(0.01)
    assert calls[0] == {"entity_id": [lamp.entity_id], "flash": "short"}
    echo.fire("snoozed")
    await asyncio.sleep(0.02)
    count = len(calls)
    await asyncio.sleep(0.02)
    assert len(calls) == count


# -- the Alarms tab --------------------------------------------------------------------


async def test_alarms_tab(hass, echo, hass_ws_client):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "libreecho/alarms/save", "device_id": device_id, "hour": 6,
                                    "minute": 0, "days": [5, 6], "label": "Run", "lights": "sunrise"})
    res = await client.receive_json()
    assert res["success"], res
    [row] = res["result"]["alarms"]
    assert row["label"] == "Run" and row["days"] == [5, 6] and row["lights"] == "sunrise"
    assert res["result"]["devices"][0]["on_echo"]
    await client.send_json_auto_id({"type": "libreecho/alarms/save", "tag": row["tag"], "hour": 6, "minute": 30})
    res = await client.receive_json()
    [moved] = res["result"]["alarms"]
    assert (moved["hour"], moved["minute"], moved["label"], moved["lights"]) == (6, 30, "Run", "sunrise")
    person = hass.data[DOMAIN]["people"].find("Austin").id
    await client.send_json_auto_id({"type": "libreecho/alarms/person", "person_id": person, "briefing": True,
                                    "prompt": "Morning {name}"})
    res = await client.receive_json()
    assert res["result"]["people"][0]["briefing"] is True
    await client.send_json_auto_id({"type": "libreecho/alarms/options", "away_pause": False, "get_ready_minutes": 45})
    res = await client.receive_json()
    assert res["result"]["options"]["away_pause"] is False and res["result"]["options"]["get_ready_minutes"] == 45
    await client.send_json_auto_id({"type": "libreecho/alarms/delete", "tag": moved["tag"]})
    res = await client.receive_json()
    assert res["result"]["alarms"] == []


async def test_alarms_survive_a_restart(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    alarms = manager(hass)
    alarm = await alarms.async_set(device_id, hour=6, minute=0, days=[0, 1], make_sure_up=True)
    await alarms.async_flush()
    again = alarms_mod.Alarms(hass)
    await again.async_load()
    assert again.alarms[alarm.tag] == Alarm(**{**alarm.__dict__})


async def test_get_ready_event(hass, echo):
    device_id = er.async_get(hass).async_get(echo.sensor).device_id
    seen = events(hass)
    soon = dt_util.now() + timedelta(minutes=25)
    await manager(hass).async_set(device_id, hour=soon.hour, minute=soon.minute, days=list(range(7)))
    await manager(hass).async_tick()
    await hass.async_block_till_done()
    assert [e["type"] for e in seen] == ["soon"] and seen[0]["minutes"] in (24, 25)
    await manager(hass).async_tick()
    await hass.async_block_till_done()
    assert len(seen) == 1
