"""Reminders by person: left through the intent (an LLM tool) or the Voices
page, spoken after the named person's next answer and only to them."""

from __future__ import annotations

from homeassistant.components import conversation
from homeassistant.components.conversation import chat_log as chat_log_module
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import chat_session, intent, llm

from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.libreecho.const import DOMAIN
from custom_components.libreecho.reminders import (
    EVENT_DELIVERED,
    INTENT_REMIND,
    Reminder,
    reminder_speech,
)
from custom_components.libreecho.speaker.manager import SpeakerResult

from .test_voice_id import AGENT_ENTITY, voice_id, ws  # noqa: F401


def people(voice_id):
    store = voice_id.speaker.store
    return store.add_person("Austin"), store.add_person("Sam Smith")


def speaking(voice_id, person):
    """Make voice ID recognise this person for every request."""

    async def result_for(text, device_id=None):
        return SpeakerResult(text, person, 0.9)

    voice_id.speaker.async_result_for = result_for


async def converse(hass, text, device_id, conversation_id=None):
    result = await conversation.async_converse(
        hass, text, conversation_id, Context(), agent_id=AGENT_ENTITY, device_id=device_id
    )
    return result.response.speech["plain"]["speech"]


async def remind(hass, device_id, person, message):
    response = await intent.async_handle(
        hass,
        "test",
        INTENT_REMIND,
        {"person": {"value": person}, "message": {"value": message}},
        device_id=device_id,
    )
    return response.speech["plain"]["speech"]


async def test_reminder_is_said_after_the_next_answer_and_only_to_them(hass: HomeAssistant, voice_id):
    austin, sam = people(voice_id)
    device = voice_id.echo.device_id
    events = async_capture_events(hass, EVENT_DELIVERED)

    # Austin talks, then leaves a reminder: it is from Austin.
    speaking(voice_id, austin)
    assert await converse(hass, "what time is it", device) == "ok"
    said = await remind(hass, device, "sam", "to take the bins out")
    assert said == "Okay, I'll remind Sam Smith the next time they talk to me."

    # Austin's next answer does not carry Sam's reminder.
    assert await converse(hass, "turn on the lights", device) == "ok"

    # Sam's does, once.
    speaking(voice_id, sam)
    assert await converse(hass, "what's the weather", device) == (
        "ok Also, Austin asked me to remind you to take the bins out."
    )
    assert await converse(hass, "and tomorrow", device) == "ok"
    assert events[-1].data["person"] == "Sam Smith"
    assert events[-1].data["from"] == "Austin"
    assert events[-1].data["device_id"] == device


async def test_not_for_unrecognised_or_guests(hass: HomeAssistant, voice_id):
    _, sam = people(voice_id)
    guest = voice_id.speaker.store.add_person("Guest", guest=True)
    hass.data[DOMAIN]["reminders"].add(sam.id, "to call Mum")
    speaking(voice_id, None)
    assert await converse(hass, "hello", voice_id.echo.device_id) == "ok"
    speaking(voice_id, guest)
    assert await converse(hass, "hello", voice_id.echo.device_id) == "ok"
    assert len(hass.data[DOMAIN]["reminders"].pending_for(sam.id)) == 1


async def test_unknown_person_and_voice_id_off(hass: HomeAssistant, voice_id):
    people(voice_id)
    said = await remind(hass, voice_id.echo.device_id, "Jo", "to feed the cat")
    assert said.startswith("I don't know Jo's voice yet")
    voice_id.speaker.store.data.settings["enabled"] = False
    said = await remind(hass, voice_id.echo.device_id, "Sam", "to feed the cat")
    assert said.startswith("I can only pass on reminders when voice ID is on")
    assert not hass.data[DOMAIN]["reminders"].items


async def test_offered_to_llm_agents_as_a_tool(hass: HomeAssistant, voice_id):
    api = await llm.async_get_api(
        hass,
        llm.LLM_API_ASSIST,
        llm.LLMContext(
            platform="test",
            context=Context(),
            language="en",
            assistant="conversation",
            device_id=voice_id.echo.device_id,
        ),
    )
    tool = next(t for t in api.tools if t.name == "libreecho__LibreEchoRemindPerson")
    assert "remind" in tool.description
    assert set(tool.parameters.schema) == {"person", "message"}


async def test_streamed_reply_gets_the_reminder_through_the_chat_log(hass: HomeAssistant, voice_id):
    """A pipeline streaming TTS hears the reminder as one more assistant delta."""
    _, sam = people(voice_id)
    hass.data[DOMAIN]["reminders"].add(sam.id, "that dinner is at seven", "Austin")
    speaking(voice_id, sam)
    deltas = []
    user_input = conversation.ConversationInput(
        text="what's the weather",
        context=Context(),
        conversation_id=None,
        device_id=voice_id.echo.device_id,
        satellite_id=None,
        language="en",
        agent_id=AGENT_ENTITY,
    )
    with (
        chat_session.async_get_chat_session(hass, None) as session,
        conversation.async_get_chat_log(
            hass, session, user_input, chat_log_delta_listener=lambda _log, d: deltas.append(d)
        ) as log,
    ):
        speech = await converse(hass, user_input.text, user_input.device_id, session.conversation_id)
        assert chat_log_module.current_chat_log.get() is log
        assert log.content[-1].content == " Also, Austin asked me to remind you that dinner is at seven."
    assert speech.endswith("remind you that dinner is at seven.")
    assert {"role": "assistant", "content": " Also, Austin asked me to remind you that dinner is at seven."} in deltas


async def test_voices_page_lists_adds_and_deletes(hass: HomeAssistant, voice_id, hass_ws_client):
    _, sam = people(voice_id)
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/voices/reminders/add", "person_id": sam.id, "text": "water the plants"})
    assert res["success"], res
    state = (await ws(client, {"type": "libreecho/voices/state"}))["result"]
    [entry] = [p for p in state["people"] if p["name"] == "Sam Smith"][0]["reminders"]
    assert entry["text"] == "to water the plants"
    await ws(client, {"type": "libreecho/voices/reminders/delete", "reminder_id": entry["id"]})
    assert not hass.data[DOMAIN]["reminders"].items
    # Forgetting a person drops their reminders too.
    hass.data[DOMAIN]["reminders"].add(sam.id, "to call Mum")
    await ws(client, {"type": "libreecho/voices/person/delete", "person_id": sam.id})
    assert not hass.data[DOMAIN]["reminders"].items


def test_speech_wording():
    one = [Reminder("1", "p", "take the bins out", "Austin")]
    assert reminder_speech(one) == "Also, Austin asked me to remind you: take the bins out."
    two = [Reminder("1", "p", "to call Mum"), Reminder("2", "p", "that the dentist rang", "Austin")]
    assert reminder_speech(two) == (
        "Also, someone asked me to remind you to call Mum. "
        "And Austin asked me to remind you that the dentist rang."
    )
