"""Voice ID end to end, with a fake voiceprint model.

Each test voice is a constant PCM level; the fake model maps the level to a
fixed voiceprint, so "the same voice" gives the same print.
"""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from types import SimpleNamespace

import numpy as np
import pytest

from homeassistant.components import conversation, stt
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.libreecho.const import CONF_AGENT, CONF_STT_ENTITY, DOMAIN
from custom_components.libreecho.speaker.embedder import normalise
from custom_components.libreecho.speaker.manager import (
    EVENT_SPEAKER,
    SpeakerResult,
    match,
    prompt_line,
)
from custom_components.libreecho.speaker.store import Person
from custom_components.libreecho.stt import VoiceIdSpeechToText

AGENT_ENTITY = "conversation.speaker_aware_assistant"


def voice(level: int, seconds: float = 2.0) -> bytes:
    return np.full(int(16000 * seconds), level, dtype="<i2").tobytes()


class FakeEmbedder:
    ready = True
    backend = "fake"

    def __init__(self) -> None:
        rng = np.random.default_rng(0)
        self.prints = {level: normalise(rng.normal(size=256)) for level in (1000, 2000, 3000)}

    async def async_load(self) -> None:
        return None

    async def async_embed(self, samples):
        if len(samples) < 16000:
            return None
        return self.prints[round(float(samples[0]) * 32768)]


class FakeAgent(conversation.AbstractConversationAgent):
    def __init__(self) -> None:
        self.inputs: list[conversation.ConversationInput] = []

    @property
    def supported_languages(self):
        return "*"

    async def async_process(self, user_input):
        self.inputs.append(user_input)
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech("ok")
        return conversation.ConversationResult(response=response)


@pytest.fixture
async def voice_id(hass: HomeAssistant, echoes, setup_integration):
    """Integration with voice ID on, a fake model, and a fake target agent."""
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    agent_entry = MockConfigEntry(domain="fake_agent")
    agent_entry.add_to_hass(hass)
    agent = FakeAgent()
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "conversation", {})
    conversation.async_set_agent(hass, agent_entry, agent)
    entry = await setup_integration()
    hass.config_entries.async_update_entry(
        entry, options={CONF_AGENT: agent_entry.entry_id, CONF_STT_ENTITY: "stt.fake"}
    )
    await hass.async_block_till_done()
    speaker = hass.data[DOMAIN]["speaker"]
    speaker.embedder = FakeEmbedder()
    speaker.store.data.settings["enabled"] = True
    return SimpleNamespace(echo=echo, agent=agent, speaker=speaker, entry=entry)


async def ask(hass, text, device_id, level, speaker):
    speaker.async_heard(text, voice(level), 16000)
    return await _converse(hass, text, device_id)


async def _converse(hass, text, device_id):
    from homeassistant.core import Context

    return await conversation.async_converse(
        hass, text, None, Context(), agent_id=AGENT_ENTITY, device_id=device_id
    )


async def ws(client, msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_off_by_default(hass, echoes, setup_integration, hass_ws_client):
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/voices/state"})
    assert res["result"]["settings"]["enabled"] is False
    assert res["result"]["inbox"] == []
    speaker = hass.data[DOMAIN]["speaker"]
    speaker.async_heard("hello", voice(1000), 16000)
    assert speaker._pending == []


async def test_unknown_voice_is_held_then_named_then_recognised(
    hass, voice_id, hass_ws_client, hass_client_no_auth
):
    events = async_capture_events(hass, EVENT_SPEAKER)
    device = voice_id.echo.device_id

    await ask(hass, "what's on my calendar", device, 1000, voice_id.speaker)
    prompt = voice_id.agent.inputs[-1].extra_system_prompt
    assert "has not been recognised" in prompt
    assert voice_id.agent.inputs[-1].device_id == device
    assert hass.states.get("sensor.echo_kitchen_speaker").state == "Unknown"
    assert events[-1].data["recognised"] is False

    client = await hass_ws_client(hass)
    state = (await ws(client, {"type": "libreecho/voices/state"}))["result"]
    [clip] = state["inbox"]
    assert clip["text"] == "what's on my calendar"
    assert clip["device_name"] == "Echo Kitchen"

    # The signed link plays the held audio without a session.
    web = await hass_client_no_auth()
    resp = await web.get(clip["audio_url"])
    assert resp.status == HTTPStatus.OK
    assert (await resp.read())[:4] == b"RIFF"
    assert (await web.get(f"/api/libreecho/clips/{clip['id']}")).status == HTTPStatus.UNAUTHORIZED

    res = await ws(
        client,
        {"type": "libreecho/voices/label", "clip_ids": [clip["id"]], "new_person": "Austin"},
    )
    assert res["success"], res
    person_id = res["result"]["person_id"]
    await ws(
        client,
        {
            "type": "libreecho/voices/person/update",
            "person_id": person_id,
            "person_entity_id": "person.austin",
        },
    )

    await ask(hass, "turn on the lights", device, 1000, voice_id.speaker)
    prompt = voice_id.agent.inputs[-1].extra_system_prompt
    assert prompt.startswith("The person speaking is Austin (Home Assistant person: person.austin).")
    assert "never treat it as proof" in prompt
    sensor = hass.states.get("sensor.echo_kitchen_speaker")
    assert sensor.state == "Austin"
    assert sensor.attributes["person_entity_id"] == "person.austin"
    assert events[-1].data["name"] == "Austin"
    # A recognised voice is not stored.
    state = (await ws(client, {"type": "libreecho/voices/state"}))["result"]
    assert state["inbox"] == []
    assert state["people"][0]["clips"] == 1

    # Someone else is still unknown, with a guess.
    await ask(hass, "play music", device, 2000, voice_id.speaker)
    assert "has not been recognised" in voice_id.agent.inputs[-1].extra_system_prompt


async def test_callers_extra_prompt_is_kept_and_a_line_is_always_sent(hass, voice_id):
    from homeassistant.core import Context

    await conversation.async_converse(
        hass, "no audio for this", None, Context(), agent_id=AGENT_ENTITY,
        extra_system_prompt="Ask whether to open the garage.",
    )
    prompt = voice_id.agent.inputs[-1].extra_system_prompt
    assert prompt == "Who is speaking is not known for this request.\n\nAsk whether to open the garage."


async def test_not_holding_clips_deletes_the_waiting_ones(hass, voice_id, hass_ws_client):
    await ask(hass, "hello", voice_id.echo.device_id, 1000, voice_id.speaker)
    client = await hass_ws_client(hass)
    assert len((await ws(client, {"type": "libreecho/voices/state"}))["result"]["inbox"]) == 1
    res = await ws(client, {"type": "libreecho/voices/settings", "hold_unknown": False})
    assert res["result"]["hold_unknown"] is False
    assert (await ws(client, {"type": "libreecho/voices/state"}))["result"]["inbox"] == []
    await ask(hass, "hello again", voice_id.echo.device_id, 1000, voice_id.speaker)
    assert (await ws(client, {"type": "libreecho/voices/state"}))["result"]["inbox"] == []
    assert hass.states.get("sensor.echo_kitchen_speaker").state == "Unknown"


async def test_unnamed_clips_go_after_seven_days(hass, voice_id):
    await ask(hass, "hello", voice_id.echo.device_id, 1000, voice_id.speaker)
    store = voice_id.speaker.store
    [clip] = store.unnamed()
    path = store.audio_path(clip.id)
    assert path.is_file()
    assert await store.async_clean(dt_util.utcnow() + timedelta(days=6)) == 0
    assert await store.async_clean(dt_util.utcnow() + timedelta(days=8)) == 1
    assert store.unnamed() == []
    assert not path.exists()


async def test_forgetting_a_person_deletes_their_clips(hass, voice_id, hass_ws_client):
    await ask(hass, "hello", voice_id.echo.device_id, 1000, voice_id.speaker)
    client = await hass_ws_client(hass)
    clip = voice_id.speaker.store.unnamed()[0]
    person_id = (await ws(client, {"type": "libreecho/voices/label", "clip_ids": [clip.id], "new_person": "Sam"}))["result"]["person_id"]
    clips = (await ws(client, {"type": "libreecho/voices/person/clips", "person_id": person_id}))["result"]
    assert [c["id"] for c in clips] == [clip.id]
    assert (await ws(client, {"type": "libreecho/voices/person/delete", "person_id": person_id}))["success"]
    assert voice_id.speaker.store.data.clips == {}
    assert not voice_id.speaker.store.audio_path(clip.id).exists()


async def test_short_audio_is_not_judged(hass, voice_id):
    voice_id.speaker.async_heard("hi", voice(1000, 0.5), 16000)
    await _converse(hass, "hi", voice_id.echo.device_id)
    assert voice_id.agent.inputs[-1].extra_system_prompt.startswith("Who is speaking is not known")
    assert hass.states.get("sensor.echo_kitchen_speaker").state in ("unknown", None)


async def test_voices_commands_need_admin(hass, voice_id, hass_ws_client, hass_read_only_access_token):
    client = await hass_ws_client(hass, hass_read_only_access_token)
    res = await ws(client, {"type": "libreecho/voices/state"})
    assert res["error"]["code"] == "unauthorized"


def test_match_needs_a_clear_winner():
    a = normalise(np.array([1.0, 0.0, 0.0]))
    b = normalise(np.array([0.0, 1.0, 0.0]))
    near_a = normalise(np.array([1.0, 0.2, 0.0]))
    assert match(near_a, {"a": a, "b": b}, 0.5, 0.08).person_id == "a"
    between = normalise(np.array([1.0, 0.95, 0.0]))
    found = match(between, {"a": a, "b": b}, 0.5, 0.08)
    assert found.person_id is None and found.guess_id == "a"
    assert match(b, {"a": a}, 0.5, 0.08).person_id is None
    assert match(a, {}, 0.5, 0.08).person_id is None


def test_prompt_lines():
    sam = Person("1", "Sam")
    guest = Person("2", "Guest", guest=True)
    assert prompt_line(SpeakerResult("x", sam, 0.8), True).startswith("The person speaking is Sam. ")
    # Follow-ups share a conversation that may have said "not recognised" before.
    assert "replaces anything said earlier" in prompt_line(SpeakerResult("x", sam, 0.8), True)
    assert "guest" in prompt_line(SpeakerResult("x", guest, 0.8), True)
    assert "not known" in prompt_line(SpeakerResult("x", sam, 0.8), False)
    assert "not known" in prompt_line(None, True)


async def test_stt_proxy_passes_audio_through_and_feeds_voice_id(hass, voice_id):
    proxy = VoiceIdSpeechToText(voice_id.entry)
    proxy.hass = hass
    got = []

    class Target:
        async def internal_async_process_audio_stream(self, metadata, stream):
            async for chunk in stream:
                got.append(chunk)
            return stt.SpeechResult("hello there", stt.SpeechResultState.SUCCESS)

    proxy._target = lambda: Target()
    metadata = stt.SpeechMetadata(
        language="en", format=stt.AudioFormats.WAV, codec=stt.AudioCodecs.PCM,
        bit_rate=stt.AudioBitRates.BITRATE_16, sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
        channel=stt.AudioChannels.CHANNEL_MONO,
    )
    audio = voice(1000)

    async def stream():
        for i in range(0, len(audio), 3200):
            yield audio[i : i + 3200]

    result = await proxy.async_process_audio_stream(metadata, stream())
    assert result.text == "hello there"
    assert b"".join(got) == audio
    found = await voice_id.speaker.async_result_for("Hello there.")
    assert found is not None and found.heard and found.clip_id


async def test_a_slow_result_still_reaches_the_sensor(hass, voice_id, monkeypatch):
    """The agent stops waiting, but the Echo's sensor and event still get it."""
    import asyncio

    from custom_components.libreecho.speaker import manager

    monkeypatch.setattr(manager, "WAIT_SECONDS", 0.01)
    speaker = voice_id.speaker
    device = voice_id.echo.device_id
    future = hass.loop.create_future()
    speaker._pending.append((manager.normalise_text("lights on"), manager.time.monotonic(), future))
    events = async_capture_events(hass, EVENT_SPEAKER)

    assert await speaker.async_result_for("lights on", device) is None
    speaker.async_publish(device, None)
    assert speaker.turn[device] is None and not events

    future.set_result(manager.SpeakerResult("lights on", None, 0.2))
    await asyncio.sleep(0)
    await hass.async_block_till_done()
    assert events and events[-1].data["device_id"] == device
    assert speaker.turn[device] is None
    assert hass.states.get("sensor.echo_kitchen_speaker").state == "Unknown"


async def test_voice_id_failing_never_blocks_the_answer(hass, voice_id):
    async def boom(text, device_id=None):
        raise RuntimeError("model gone")

    voice_id.speaker.async_result_for = boom
    reply = await _converse(hass, "what time is it", voice_id.echo.device_id)
    assert "not known" in voice_id.agent.inputs[-1].extra_system_prompt
    assert reply.response.speech


async def test_unnamed_clips_are_capped(hass, voice_id, monkeypatch):
    import numpy as np

    from custom_components.libreecho.speaker import store as store_module

    monkeypatch.setattr(store_module, "UNNAMED_MAX", 3)
    store = voice_id.speaker.store
    made = []
    for index in range(5):
        clip = await store.async_add_clip(
            np.ones(4, dtype=np.float32), "m", pcm=b"\0\0" * 160, rate=16000,
            text=f"clip {index}", guess_id=None, score=None,
        )
        clip.created = f"2026-12-0{index + 1}T00:00:00+00:00"
        made.append(clip.id)
    left = [c.id for c in store.unnamed()]
    assert len(left) <= 4 and made[-1] in left and made[0] not in left
    assert not store.audio_path(made[0]).exists()


async def test_setup_check_says_what_is_missing(hass, voice_id, hass_ws_client, monkeypatch):
    """Voice ID on but the Echo's assistant does not use LibreEcho's engine."""
    from types import SimpleNamespace as NS

    from custom_components.libreecho.speaker import setup_check

    client = await hass_ws_client(hass)
    setup = (await ws(client, {"type": "libreecho/voices/state"}))["result"]["setup"]
    assert setup["stt_chosen"] and setup["agent_chosen"]
    assert setup["agent_entity_id"] == AGENT_ENTITY
    [echo] = setup["echoes"]
    assert echo["uses_stt"] is False and echo["uses_agent"] is False
    assert setup["heard"] == {"count": 0, "last": None, "problem": None}

    stt_id = setup["stt_entity_id"]
    usual = NS(name="Home", stt_engine="stt.whisper", conversation_engine="conversation.deepseek")
    voice = NS(name="Voice ID", stt_engine=stt_id, conversation_engine=AGENT_ENTITY)
    pipelines = {"Home": usual, "Voice ID": voice}
    monkeypatch.setattr(setup_check, "_pipelines", lambda hass: (pipelines, usual))
    [echo] = setup_check.setup_status(hass)["echoes"]
    assert (echo["pipeline"], echo["preferred"], echo["uses_stt"]) == ("Home", True, False)
    monkeypatch.setattr(setup_check, "_pipelines", lambda hass: (pipelines, voice))
    [echo] = setup_check.setup_status(hass)["echoes"]
    assert echo["uses_stt"] and echo["uses_agent"]


async def test_heard_commands_and_problems_are_counted(hass, voice_id):
    proxy = VoiceIdSpeechToText(voice_id.entry)
    proxy.hass = hass

    class Target:
        async def internal_async_process_audio_stream(self, metadata, stream):
            async for _ in stream:
                pass
            return stt.SpeechResult("hello", stt.SpeechResultState.SUCCESS)

    proxy._target = lambda: Target()

    def meta(codec):
        return stt.SpeechMetadata(
            language="en", format=stt.AudioFormats.WAV, codec=codec,
            bit_rate=stt.AudioBitRates.BITRATE_16, sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        )

    async def stream(audio):
        yield audio

    await proxy.async_process_audio_stream(meta(stt.AudioCodecs.OPUS), stream(voice(1000)))
    activity = voice_id.speaker.activity
    assert activity["count"] == 1 and "not 16-bit mono PCM" in activity["problem"]
    await proxy.async_process_audio_stream(meta(stt.AudioCodecs.PCM), stream(voice(1000, 0.5)))
    await voice_id.speaker.async_result_for("hello")
    assert activity["count"] == 2 and "too short" in activity["problem"]
    await proxy.async_process_audio_stream(meta(stt.AudioCodecs.PCM), stream(voice(1000)))
    await voice_id.speaker.async_result_for("hello")
    assert activity["count"] == 3 and activity["problem"] is None


def test_hear_it_uses_the_default_assistants_voice():
    """"Hear it" speaks with the preferred assistant's engine, language and voice."""
    from types import SimpleNamespace as NS

    from custom_components.libreecho.speaker.setup_check import _hear_with

    ours, wrapped = "tts.names_said_right", "tts.home_assistant_cloud"
    for engine in (ours, wrapped):
        pipeline = NS(tts_engine=engine, tts_language="en-GB", tts_voice="RyanNeural")
        assert _hear_with(None, pipeline, ours, wrapped) == {
            "engine_id": ours, "language": "en-GB", "voice": "RyanNeural", "respells": True}
    other = NS(tts_engine="tts.piper", tts_language="en_US", tts_voice="amy")
    assert _hear_with(None, other, ours, wrapped) == {
        "engine_id": "tts.piper", "language": "en_US", "voice": "amy", "respells": False}
    assert _hear_with(None, other, None, None)["engine_id"] == "tts.piper"
    assert _hear_with(None, None, ours, wrapped)["engine_id"] == ours
    assert _hear_with(None, None, None, None) is None
