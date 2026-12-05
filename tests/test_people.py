"""The People layer: one answer per request about who said it."""

from __future__ import annotations

import numpy as np
import pytest

from homeassistant.components import conversation
from homeassistant.core import Context
from homeassistant.helpers import area_registry as ar, device_registry as dr, intent
from homeassistant.helpers import issue_registry as ir

from custom_components.libreecho.const import DOMAIN
from custom_components.libreecho.people import KNOWN, PROBABLY, UNKNOWN
from custom_components.libreecho.speaker.embedder import normalise

from .test_voice_id import AGENT_ENTITY, voice, voice_id, ws  # noqa: F401

CLOSE = 3000  # a voice a bit like Austin's: under the bar, inside the band


@pytest.fixture
async def household(hass, voice_id):  # noqa: F811
    """Austin (level 1000, linked) is known; level 3000 sounds a bit like Austin."""
    embedder = voice_id.speaker.embedder
    austin = embedder.prints[1000]
    other = embedder.prints[2000]
    side = normalise(other - np.dot(other, austin) * austin)
    embedder.prints[CLOSE] = normalise(0.45 * austin + np.sqrt(1 - 0.45**2) * side)
    store = voice_id.speaker.store
    await ask(hass, "hello", voice_id, 1000)
    person = store.add_person("Austin")
    store.update_person(person.id, person_entity_id="person.austin")
    store.label([c.id for c in store.unnamed()], person.id)
    hass.data[DOMAIN]["people"].async_people_changed()
    await hass.async_block_till_done()
    voice_id.person = person
    voice_id.people = hass.data[DOMAIN]["people"]
    return voice_id


async def ask(hass, text, vid, level, seconds=2.0, conversation_id=None):
    vid.speaker.async_heard(text, voice(level, seconds), 16000)
    return await conversation.async_converse(
        hass, text, conversation_id, Context(), agent_id=AGENT_ENTITY,
        device_id=vid.echo.device_id,
    )


def prompt(vid) -> str:
    return vid.agent.inputs[-1].extra_system_prompt


async def test_known_voice_is_recorded_and_last_heard(hass, household):
    area = ar.async_get(hass).async_create("Kitchen")
    dr.async_get(hass).async_update_device(household.echo.device_id, area_id=area.id)
    await ask(hass, "what time is it", household, 1000)
    assert prompt(household).startswith("The person speaking is Austin")
    [row] = household.people.history[-1:]
    assert row["name"] == "Austin" and row["confidence"] == KNOWN
    assert row["text"] == "what time is it" and row["reply"] == "ok"
    assert row["area"] == "Kitchen"
    await hass.async_block_till_done()
    sensor = hass.states.get("sensor.austin_last_heard")
    assert sensor.state == "Kitchen"
    assert sensor.attributes["device_id"] == household.echo.device_id
    assert hass.states.get("sensor.echo_kitchen_speaker").attributes["confidence"] == KNOWN


async def test_probably_uses_the_name_but_holds_reminders(hass, household):
    household.people.speaker.store.data.settings["hold_unknown"] = False
    hass.data[DOMAIN]["reminders"].add(household.person.id, "to call Mum", "Enrie")
    await ask(hass, "play something", household, CLOSE)
    line = prompt(household)
    assert "is probably Austin" in line and "isn't sure" in line
    assert "remind" not in household.agent.inputs[-1].text
    assert hass.data[DOMAIN]["reminders"].pending_for(household.person.id)
    assert household.people.history[-1]["confidence"] == PROBABLY
    # Probably still says where they were last heard.
    await hass.async_block_till_done()
    assert hass.states.get("sensor.austin_last_heard").attributes["confidence"] == PROBABLY

    reply = await ask(hass, "and the weather", household, 1000)
    assert "remind you to call Mum" in reply.response.speech["plain"]["speech"]


async def test_short_follow_up_keeps_the_speaker(hass, household):
    await ask(hass, "set a timer", household, 1000, conversation_id="c1")
    await ask(hass, "yes", household, 1000, seconds=0.5, conversation_id="c1")
    assert prompt(household).startswith("The person speaking is Austin")
    assert household.people.history[-1]["follow_up"] is True
    assert household.people.history[-1]["confidence"] == KNOWN
    # Another conversation does not inherit it.
    await ask(hass, "yes", household, 1000, seconds=0.5, conversation_id="c2")
    assert "not known" in prompt(household)


async def test_a_clearly_different_voice_switches(hass, household):
    store = household.speaker.store
    await ask(hass, "hi", household, 2000)
    enrie = store.add_person("Enrie")
    store.update_person(enrie.id, person_entity_id="person.enrie")
    store.label([c.id for c in store.unnamed()], enrie.id)
    await ask(hass, "set a timer", household, 1000, conversation_id="c1")
    await ask(hass, "make it ten minutes", household, 2000, conversation_id="c1")
    assert prompt(household).startswith("The person speaking is Enrie")


async def test_its_enrie_holds_for_the_conversation(hass, household):
    await ask(hass, "what's on today", household, 2000, conversation_id="c1")
    store = household.speaker.store
    enrie = store.add_person("Enrie")
    store.update_person(enrie.id, person_entity_id="person.enrie")
    # The assistant asked; the answer arrives as a tool call during the turn.
    turn = household.people.current(household.echo.device_id)
    assert turn.confidence == UNKNOWN
    response = await intent.async_handle(
        hass, "test", "LibreEchoIAm", {"name": {"value": "enrie"}},
        device_id=household.echo.device_id,
    )
    assert "Thanks, Enrie" in response.speech["plain"]["speech"]
    assert turn.confidence == PROBABLY and turn.claimed
    [clip] = store.unnamed()
    assert clip.guess_id == enrie.id and clip.person_id is None  # not learned
    # Later turns in the same conversation keep it.
    await ask(hass, "and tomorrow", household, 2000, conversation_id="c1")
    assert "said they are Enrie" in prompt(household)


async def test_household_members_must_be_linked(hass, household):
    store = household.speaker.store
    sam = store.add_person("Sam")
    guest = store.add_person("Grandma", guest=True)
    household.people.async_people_changed()
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"link_person_{sam.id}")
    assert not issues.async_get_issue(DOMAIN, f"link_person_{guest.id}")
    assert not issues.async_get_issue(DOMAIN, f"link_person_{household.person.id}")
    store.update_person(sam.id, person_entity_id="person.sam")
    household.people.async_people_changed()
    assert not issues.async_get_issue(DOMAIN, f"link_person_{sam.id}")


async def test_preferences_reach_the_prompt(hass, household, hass_ws_client):
    client = await hass_ws_client(hass)
    res = await ws(client, {
        "type": "libreecho/voices/person/update", "person_id": household.person.id,
        "call_name": "Az", "reply_style": "short",
    })
    assert res["success"], res
    await ask(hass, "hi", household, 1000)
    line = prompt(household)
    assert "You can call them Az." in line and "Az prefers short replies." in line
    state = (await ws(client, {"type": "libreecho/voices/state"}))["result"]
    assert state["people"][0]["reply_style"] == "short"
    assert state["people"][0]["last_heard"]["device_id"] == household.echo.device_id


async def test_history_commands(hass, household, hass_ws_client, hass_read_only_access_token):
    await ask(hass, "one", household, 1000)
    household.speaker.store.data.settings["hold_unknown"] = False
    await ask(hass, "two", household, 2000)
    client = await hass_ws_client(hass)
    res = (await ws(client, {"type": "libreecho/history/list"}))["result"]
    assert [h["text"] for h in res["history"][:2]] == ["two", "one"]
    res = (await ws(client, {"type": "libreecho/history/list", "confidence": "unknown"}))["result"]
    texts = {h["text"] for h in res["history"]}
    assert "two" in texts and "one" not in texts
    res = (await ws(client, {"type": "libreecho/history/list", "person_id": household.person.id}))["result"]
    assert "one" in [h["text"] for h in res["history"]]
    assert (await ws(client, {"type": "libreecho/history/clear"}))["success"]
    assert household.people.history == []
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    assert not (await ws(reader, {"type": "libreecho/history/list"}))["success"]
