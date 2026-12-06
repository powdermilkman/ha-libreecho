"""Saying people's names right: the respelling, the text-to-speech proxy,
the Voices page field and the Echo's own announcements."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from homeassistant.components import tts
from homeassistant.config_entries import ConfigFlow
from homeassistant.setup import async_setup_component

from custom_components.libreecho.const import CONF_TTS_ENTITY, DOMAIN
from custom_components.libreecho.pronounce import Respeller, spoken_name
from custom_components.libreecho.speaker.store import Person

from .test_people import household  # noqa: F401
from .test_plugins import echo_actions
from .test_voice_id import voice_id, ws  # noqa: F401


def people(*specs: tuple[str, str | None, str | None]) -> list[Person]:
    return [
        Person(id=str(i), name=name, call_name=call, pronunciation=say)
        for i, (name, call, say) in enumerate(specs)
    ]


ENRIE = people(("Enrie Smith", None, "En-ree"), ("Austin", None, None))


def test_spoken_name_is_call_name_else_first_name():
    assert spoken_name(Person(id="1", name="Enrie Smith")) == "Enrie"
    assert spoken_name(Person(id="1", name="Enrie Smith", call_name="Ree")) == "Ree"


def test_respell_whole_words_any_case():
    say = Respeller.for_people(ENRIE).respell
    assert say("Hi Enrie, Enrie's book is ready. ENRIE!") == "Hi En-ree, En-ree's book is ready. En-ree!"
    assert say("Henrie and Enriette stay as they are") == "Henrie and Enriette stay as they are"
    assert say("Hi Austin") == "Hi Austin"


def test_longest_name_first_and_call_names():
    say = Respeller.for_people(
        people(("Mary", None, "Mair-ee"), ("Mary Ann Lee", "Mary Ann", "Mare-ee Ann"))
    ).respell
    assert say("Mary Ann and Mary") == "Mare-ee Ann and Mair-ee"


def test_no_spellings_no_change_and_key_follows_spellings():
    none = Respeller.for_people(people(("Austin", None, None), ("Sam", None, "sam")))
    assert none.rules == () and none.key == "" and none.respell("Hi Sam") == "Hi Sam"
    a = Respeller.for_people(ENRIE).key
    b = Respeller.for_people(people(("Enrie", None, "On-ree"))).key
    assert a and b and a != b


async def _pieces(*parts: str) -> AsyncGenerator[str]:
    for part in parts:
        yield part


@pytest.mark.parametrize(
    "parts",
    [
        ("Hi En", "rie, how", " are you", "?"),
        ("Hi ", "Enrie", "'s", " back"),
        ("H", "i Enri", "e"),
        ("Hi Enrie", ""),
    ],
)
async def test_stream_respells_names_split_between_pieces(parts):
    respeller = Respeller.for_people(ENRIE)
    out = [p async for p in respeller.stream(_pieces(*parts))]
    assert "".join(out) == respeller.respell("".join(parts))
    assert "Enrie" not in "".join(out)


async def test_stream_multiword_name_split():
    respeller = Respeller.for_people(people(("Mary Ann Lee", "Mary Ann", "Mare-ee Ann")))
    out = [p async for p in respeller.stream(_pieces("Hello Mary", " ", "Ann, ", "and bye"))]
    assert "".join(out) == "Hello Mare-ee Ann, and bye"


# -- the text-to-speech proxy -------------------------------------------------


class FakeVoice(tts.TextToSpeechEntity):
    """A text-to-speech engine that 'speaks' the text it got, as bytes."""

    _attr_name = "Fake voice"
    _attr_unique_id = "fake-voice"
    _attr_default_language = "en"
    _attr_supported_languages = ["en", "de"]
    _attr_supported_options = ["voice"]
    _attr_default_options = {"voice": "Jenny"}

    def __init__(self) -> None:
        self.heard: list[tuple[str, dict]] = []

    async def async_get_tts_audio(self, message, language, options):
        self.heard.append((message, dict(options)))
        return "mp3", message.encode()


class FakeFlow(ConfigFlow):
    VERSION = 1


@pytest.fixture
async def proxy(hass, household):  # noqa: F811
    assert await async_setup_component(hass, "tts", {})
    fake = FakeVoice()

    async def setup_platform(hass, entry, add):
        add([fake])

    async def setup_entry(hass, entry):
        await hass.config_entries.async_forward_entry_setups(entry, ["tts"])
        return True

    mock_integration(hass, MockModule("fake_voice", async_setup_entry=setup_entry))
    mock_platform(hass, "fake_voice.tts", MockPlatform(async_setup_entry=setup_platform))
    mock_platform(hass, "fake_voice.config_flow")
    fake_entry = MockConfigEntry(domain="fake_voice")
    fake_entry.add_to_hass(hass)
    with mock_config_flow("fake_voice", FakeFlow):
        assert await hass.config_entries.async_setup(fake_entry.entry_id)
    entry = household.entry
    # Changing options reloads the integration; keep the fake voice model.
    with patch("custom_components.libreecho.speaker.embedder.Embedder.async_load"):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_TTS_ENTITY: fake.entity_id}
        )
        await hass.async_block_till_done()
    # Changing options reloads the integration: pick up its new objects.
    fake_model = household.speaker.embedder
    household.speaker = hass.data[DOMAIN]["speaker"]
    household.speaker.embedder = fake_model
    household.person = household.speaker.store.data.people[household.person.id]
    household.speaker.store.update_person(household.person.id, name="Enrie", pronunciation="En-ree")
    household.fake = fake
    household.tts_id = "tts.names_said_right"
    assert hass.states.get(household.tts_id) is not None
    return household


async def test_proxy_says_names_right_with_the_same_voice(hass, proxy):
    media = tts.generate_media_source_id(hass, "Thanks, Enrie.", engine=proxy.tts_id, cache=False)
    ext, data = await tts.async_get_media_source_audio(hass, media)
    assert (ext, data) == ("mp3", b"Thanks, En-ree.")
    assert proxy.fake.heard == [("Thanks, En-ree.", {"voice": "Jenny"})]


async def test_proxy_streams_and_a_new_spelling_isnt_cached(hass, proxy):
    stream = tts.async_create_stream(hass, proxy.tts_id, options={"voice": "Guy"})
    stream.async_set_message_stream(_pieces("Hi En", "rie, good", " night."))
    data = b"".join([c async for c in stream.async_stream_result()])
    assert data == b"Hi En-ree, good night."
    assert proxy.fake.heard[-1] == ("Hi En-ree, good night.", {"voice": "Guy"})

    async def say(text):
        media = tts.generate_media_source_id(hass, text, engine=proxy.tts_id)
        return (await tts.async_get_media_source_audio(hass, media))[1]

    assert await say("Bye Enrie") == b"Bye En-ree"
    proxy.speaker.store.update_person(proxy.person.id, pronunciation="On-ree")
    assert await say("Bye Enrie") == b"Bye On-ree"


async def test_proxy_passes_voices_and_languages_through(hass, proxy):
    entity = hass.data[tts.const.DATA_COMPONENT].get_entity(proxy.tts_id)
    assert entity.supported_languages == ["en", "de"]
    assert entity.default_language == "en"
    assert "voice" in entity.supported_options


# -- the Voices page and the Echo's own voice -----------------------------------


async def test_voices_page_sets_the_spelling(hass, household, hass_ws_client):  # noqa: F811
    client = await hass_ws_client(hass)
    update = {"type": "libreecho/voices/person/update", "person_id": household.person.id}
    assert (await ws(client, {**update, "pronunciation": "  Aw-stin "}))["success"]
    state = (await ws(client, {"type": "libreecho/voices/state"}))["result"]
    me = state["people"][0]
    assert (me["pronunciation"], me["spoken_name"]) == ("Aw-stin", "Austin")
    assert state["setup"]["tts_chosen"] is False
    assert (await ws(client, {**update, "pronunciation": ""}))["success"]
    assert household.person.pronunciation is None
    assert not (await ws(client, {**update, "pronunciation": "x" * 65}))["success"]


async def test_echo_announcements_say_names_right(hass, household):  # noqa: F811
    calls = echo_actions(hass, "echo_kitchen")
    household.speaker.store.update_person(household.person.id, pronunciation="Aw-stin")
    await hass.services.async_call(
        DOMAIN, "say", {"message": "Austin, dinner", "device_id": household.echo.device_id}, blocking=True
    )
    assert calls == [("announce", {"text": "Aw-stin, dinner"})]

