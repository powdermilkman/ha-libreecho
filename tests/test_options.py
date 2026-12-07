"""LibreEcho's own options, set from the Settings tab instead of Configure."""

from __future__ import annotations

from homeassistant.helpers import entity_registry as er

from custom_components.libreecho.const import CONF_LOCATION_ENTITY, SUBENTRY_MUSIC_FOLLOW


async def call(client, msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_options_are_set_from_the_tab(hass, echoes, setup_integration, hass_ws_client):
    entry = await setup_integration()
    hass.states.async_set("calendar.family", "off", {"friendly_name": "Family"})
    assert hass.states.get("conversation.speaker_aware_assistant") is None
    client = await hass_ws_client(hass)

    state = (await call(client, {"type": "libreecho/options/state"}))["result"]
    agent = next(f for f in state["fields"] if f["key"] == "agent_id")
    assert any(c["id"] == "conversation.home_assistant" for c in agent["choices"])
    calendars = next(f for f in state["fields"] if f["key"] == "household_calendars")
    assert calendars["multiple"] and calendars["choices"] == [{"id": "calendar.family", "name": "Family"}]
    assert not entry.supports_options, "the options moved to the sidebar"

    reply = await call(client, {
        "type": "libreecho/options/save",
        "options": {"agent_id": "conversation.home_assistant", "household_calendars": ["calendar.family"],
                    "wake_trainer_url": "http://192.168.1.127:8789", "browser_token": "secret"},
    })
    assert reply["success"]
    await hass.async_block_till_done()
    assert entry.options == {
        "agent_id": "conversation.home_assistant", "household_calendars": ["calendar.family"],
        "wake_trainer_url": "http://192.168.1.127:8789", "browser_token": "secret",
    }
    # Saved and reloaded, as after Configure: the wrapping agent exists now.
    assert hass.states.get("conversation.speaker_aware_assistant") is not None
    state = reply["result"]
    token = next(f for f in state["fields"] if f["key"] == "browser_token")
    assert token["value"] is None and token["is_set"], "the token is never sent back"

    # Unchanged token (null) is kept; empty clears the others.
    assert (await call(client, {"type": "libreecho/options/save",
                                "options": {"browser_token": None, "wake_trainer_url": ""}}))["success"]
    await hass.async_block_till_done()
    assert entry.options["browser_token"] == "secret" and "wake_trainer_url" not in entry.options


async def test_options_refuse_bad_values(hass, echoes, setup_integration, hass_ws_client, hass_read_only_access_token):
    entry = await setup_integration()
    await call(await hass_ws_client(hass), {
        "type": "libreecho/options/save", "options": {"agent_id": "conversation.home_assistant"}})
    await hass.async_block_till_done()
    ours = next(
        e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.domain == "conversation"
    )
    client = await hass_ws_client(hass)
    reply = await call(client, {"type": "libreecho/options/save", "options": {"agent_id": ours}})
    assert not reply["success"] and "not LibreEcho's own" in reply["error"]["message"]
    reply = await call(client, {"type": "libreecho/options/save", "options": {"wake_trainer_url": "nas:8789"}})
    assert not reply["success"]
    reply = await call(client, {"type": "libreecho/options/save", "options": {"nope": "x"}})
    assert not reply["success"]
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    assert not (await call(reader, {"type": "libreecho/options/state"}))["success"]


async def test_music_follow_people_from_the_tab(hass, echoes, setup_integration, hass_ws_client):
    entry = await setup_integration()
    hass.states.async_set("sensor.austin_area", "Kitchen", {"friendly_name": "Austin area"})
    hass.states.async_set("sensor.sam_area", "Den")
    client = await hass_ws_client(hass)
    reply = await call(client, {"type": "libreecho/music_follow/save", "name": "Austin",
                                "location_entity_id": "sensor.austin_area"})
    assert reply["success"]
    await hass.async_block_till_done()
    [sub] = entry.subentries.values()
    assert sub.subentry_type == SUBENTRY_MUSIC_FOLLOW and sub.title == "Austin"
    assert hass.states.get("switch.music_follows_austin") is not None

    reply = await call(client, {"type": "libreecho/music_follow/save", "subentry_id": sub.subentry_id,
                                "name": "Austin T", "location_entity_id": "sensor.sam_area"})
    assert reply["success"]
    await hass.async_block_till_done()
    sub = entry.subentries[sub.subentry_id]
    assert sub.title == "Austin T" and sub.data[CONF_LOCATION_ENTITY] == "sensor.sam_area"
    state = (await call(client, {"type": "libreecho/options/state"}))["result"]
    assert state["music_follow"] == [{"id": sub.subentry_id, "name": "Austin T", "location": "sensor.sam_area"}]

    bad = await call(client, {"type": "libreecho/music_follow/save", "name": "X", "location_entity_id": "light.x"})
    assert not bad["success"]
    assert (await call(client, {"type": "libreecho/music_follow/remove", "subentry_id": sub.subentry_id}))["success"]
    await hass.async_block_till_done()
    assert not entry.subentries
