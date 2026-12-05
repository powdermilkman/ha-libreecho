"""The household inbox: notifications glow until read; reminders follow voice ID; calendars feed both."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import ServiceCall, SupportsResponse, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.libreecho.const import CONF_HOUSEHOLD_CALENDARS, DOMAIN
from custom_components.libreecho.inbox import inbox_speech

from .test_people import CLOSE, ask, household, prompt  # noqa: F401
from .test_voice_id import voice_id, ws  # noqa: F401


def echo_inbox_actions(hass, node="echo_kitchen"):
    calls: list = []
    for action in ("set_ambient", "clear_ambient", "set_inbox", "announce"):

        @callback
        def handler(call: ServiceCall, action=action) -> None:
            calls.append((action, dict(call.data)))

        hass.services.async_register("esphome", f"{node}_{action}", handler)
    return calls


async def settle(hass):
    await hass.async_block_till_done()
    await hass.async_block_till_done()


async def test_notification_glows_and_action_press_reads_it(hass, household):
    calls = echo_inbox_actions(hass)
    await hass.services.async_call(
        DOMAIN, "notify", {"message": "The washing is done", "title": "Laundry"}, blocking=True
    )
    await settle(hass)
    assert ("set_ambient", {"name": "inbox", "colour": "#FFB000", "effect": "Breathe",
                            "brightness": 60, "minutes": 0}) in calls
    assert ("set_inbox", {"count": 1}) in calls

    # The Echo's Inbox event entity fires "read" after a short Action press.
    event = er.async_get(hass).async_get_or_create(
        "event", "esphome", "02:00:00:00:00:01/0/event/Inbox", device_id=household.echo.device_id
    )
    hass.states.async_set(event.entity_id, "unknown")
    hass.states.async_set(event.entity_id, dt_util.utcnow().isoformat(), {"event_type": "read"})
    await settle(hass)
    assert ("announce", {"text": "You have one notification. Laundry: The washing is done."}) in calls
    assert ("clear_ambient", {"name": "inbox"}) in calls
    assert calls[-1] == ("set_inbox", {"count": 0})
    assert hass.data[DOMAIN]["reminders"].items == {}


async def test_notify_entity_and_read_intent(hass, household):
    echo_inbox_actions(hass)
    await hass.services.async_call(
        "notify", "send_message", {"entity_id": "notify.libreecho", "message": "Door left open"},
        blocking=True,
    )
    await settle(hass)
    response = await intent.async_handle(
        hass, "test", "LibreEchoReadInbox", {}, device_id=household.echo.device_id
    )
    assert response.speech["plain"]["speech"] == "You have one notification. Door left open."
    response = await intent.async_handle(
        hass, "test", "LibreEchoReadInbox", {}, device_id=household.echo.device_id
    )
    assert response.speech["plain"]["speech"] == "There's nothing in your inbox."


async def test_general_reminder_goes_to_a_probable_speaker_not_a_stranger(hass, household):
    await hass.services.async_call(
        DOMAIN, "notify", {"message": "Bins go out tonight", "kind": "reminder"}, blocking=True
    )
    reply = await ask(hass, "what time is it", household, 2000)  # nobody we know
    assert "Bins" not in reply.response.speech["plain"]["speech"]
    reply = await ask(hass, "what time is it", household, CLOSE)  # probably Austin
    assert reply.response.speech["plain"]["speech"].endswith("Also, a reminder: Bins go out tonight.")
    assert hass.data[DOMAIN]["reminders"].items == {}


async def test_personal_reminder_waits_for_a_sure_voice_then_escalates(hass, household):
    calls = echo_inbox_actions(hass)
    await hass.services.async_call(
        DOMAIN, "notify",
        {"message": "Call the vet", "kind": "reminder", "person": "person.austin"},
        blocking=True,
    )
    await settle(hass)
    assert not any(c[0] == "set_ambient" for c in calls), "a reminder does not glow at first"
    reply = await ask(hass, "hi", household, CLOSE)  # only probably Austin: held
    assert "vet" not in reply.response.speech["plain"]["speech"]
    item = next(iter(hass.data[DOMAIN]["reminders"].items.values()))
    item.created = (dt_util.utcnow() - timedelta(hours=4)).isoformat()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await settle(hass)
    assert item.escalated
    assert any(c[0] == "set_ambient" for c in calls)
    text = inbox_speech([item], {household.person.id: "Austin"})
    assert text == "You have one notification. For Austin, Call the vet."
    reply = await ask(hass, "hi", household, 1000)  # Austin for sure: said and cleared
    assert reply.response.speech["plain"]["speech"].endswith("Also, a reminder: Call the vet.")


async def test_household_calendar_event_becomes_a_notification_in_its_area(hass, household, monkeypatch):
    from homeassistant.helpers import area_registry as ar  # noqa: PLC0415
    from homeassistant.helpers import device_registry as dr

    calls = echo_inbox_actions(hass)
    kitchen = ar.async_get(hass).async_create("Kitchen")
    dr.async_get(hass).async_update_device(household.echo.device_id, area_id=kitchen.id)
    start = dt_util.now() + timedelta(seconds=30)

    async def get_events(call: ServiceCall):
        return {"calendar.home": {"events": [
            {"start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(),
             "summary": "Pizza night", "location": "Kitchen"},
            {"start": start.date().isoformat(), "end": start.date().isoformat(), "summary": "All day"},
        ]}}

    hass.services.async_register("calendar", "get_events", get_events, supports_response=SupportsResponse.ONLY)
    hass.states.async_set("calendar.home", "off")
    # Changing options reloads LibreEcho; read the household list as the plugin would.
    plugin = hass.data[DOMAIN]["plugins"].plugins["calendar"]
    options = {**household.entry.options, CONF_HOUSEHOLD_CALENDARS: ["calendar.home"]}
    monkeypatch.setattr(
        type(plugin), "sources",
        lambda self: [(c, None, "notification") for c in options[CONF_HOUSEHOLD_CALENDARS]],
    )
    await plugin._poll()
    assert hass.data[DOMAIN]["reminders"].items == {}, "added at the start time, not before"
    async_fire_time_changed(hass, start + timedelta(seconds=1))
    await settle(hass)
    [item] = hass.data[DOMAIN]["reminders"].items.values()
    assert (item.text, item.kind, item.source, item.device_ids) == (
        "Pizza night", "notification", "calendar", [household.echo.device_id]
    )
    assert ("set_inbox", {"count": 1}) in calls


async def test_calendar_sources_from_people_and_options(hass, household, hass_ws_client):
    client = await hass_ws_client(hass)
    for field, value in (("calendar", "calendar.austin"), ("calendar_as", "notification")):
        await ws(client, {
            "type": "libreecho/plugins/person_setting", "key": "calendar",
            "person_id": household.person.id, "field": field, "value": value,
        })
    plugin = hass.data[DOMAIN]["plugins"].plugins["calendar"]
    assert plugin.sources() == [("calendar.austin", household.person.id, "notification")]
