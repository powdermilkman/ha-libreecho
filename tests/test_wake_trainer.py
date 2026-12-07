"""New wake word versions from the trainer reach the Echos (wake_trainer.py)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import pytest

from homeassistant.core import ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.libreecho import wake_trainer
from custom_components.libreecho.const import CONF_WAKE_TRAINER_URL, DOMAIN
from custom_components.libreecho.wake_trainer import (
    echo_manifest,
    version_label,
    is_version_of,
    rebase,
    trainer_word_key,
    version_name,
)

TRAINER = "http://192.168.1.127:8789"
MANIFEST = {
    "type": "micro",
    "wake_word": "Hey Subtlety",
    "author": "Wake Word Trainer",
    "model": "hey_subtlety.tflite",
    "version": 2,
    "micro": {"probability_cutoff": 0.97, "sliding_window_size": 5, "feature_step_size": 10, "tensor_arena_size": 26080},
}


def test_names():
    assert trainer_word_key("Hey Subtlety") == "hey_subtlety"
    assert trainer_word_key("  Hey,   Subtlety! ") == "hey_subtlety"
    assert trainer_word_key("!!!").startswith("wakeword_")
    name = version_name("hey_subtlety", "ABCDEF0123456789" + "0" * 48)
    assert name == "hey_subtlety-abcdef01"
    assert is_version_of(name, "hey_subtlety")
    assert not is_version_of("hey_subtlety", "hey_subtlety")
    assert not is_version_of("hey_subtlety_two-abcdef01", "hey_subtlety")
    assert not is_version_of("alexa", "hey_subtlety")
    assert len(version_name("x" * 100, "f" * 64)) == 63


def test_rebase_keeps_the_configured_address():
    # The trainer in Docker may advertise its container address.
    assert (
        rebase("http://172.17.0.2:8789/api/trained_wake_words/a.tflite?v=1", TRAINER + "/")
        == "http://192.168.1.127:8789/api/trained_wake_words/a.tflite?v=1"
    )


def test_each_version_gets_its_own_name():
    row = {"calibration_generated_at": "2026-12-06T19:52:58.706772+00:00"}
    assert version_label("hey subtlety", row, "fe0cdc37" + "0" * 56) == "hey subtlety (Dec 6 19:52)"
    assert version_label("hey subtlety", {}, "fe0cdc37" + "0" * 56) == "hey subtlety (fe0cdc37)"
    assert version_label("hey subtlety", {"calibration_generated_at": "soon"}, "ab" * 32) == "hey subtlety (abababab)"


def test_manifest_names_the_echo_file():
    text = echo_manifest(MANIFEST, "hey_subtlety-abcdef01")
    assert json.loads(text) == {**MANIFEST, "model": "hey_subtlety-abcdef01.tflite"}
    with pytest.raises(HomeAssistantError):
        echo_manifest({**MANIFEST, "type": "legacy"}, "x")
    with pytest.raises(HomeAssistantError):
        echo_manifest({**MANIFEST, "author": "a" * 5000}, "x")


@dataclass
class AssistSatelliteWakeWord:
    """Shaped like Home Assistant's (importing assist_satellite needs its audio libraries)."""

    id: str
    wake_word: str
    trained_languages: list[str] = field(default_factory=list)


@dataclass
class AssistSatelliteConfiguration:
    available_wake_words: list[AssistSatelliteWakeWord]
    active_wake_words: list[str]
    max_active_wake_words: int


class FakeSatellite:
    """The Echo's Assist satellite: its wake words and the active one."""

    def __init__(self) -> None:
        self.config = AssistSatelliteConfiguration(
            available_wake_words=[AssistSatelliteWakeWord("alexa", "Alexa", ["en"])],
            active_wake_words=["alexa"],
            max_active_wake_words=1,
        )

    def async_get_configuration(self):
        return self.config

    async def async_set_configuration(self, config):
        ids = {w.id for w in self.config.available_wake_words}
        self.config.active_wake_words = [w for w in config.active_wake_words if w in ids]


def trainer_api(aioclient_mock, model: bytes, phrase: str = "Hey Subtlety"):
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{TRAINER}/api/auto_train", json={"config": {"wake_phrase": phrase}})
    aioclient_mock.get(
        f"{TRAINER}/api/trained_wake_words/catalog",
        json={
            "ok": True,
            "wake_words": [
                {
                    "key": "hey_subtlety",
                    "json_url": "http://172.17.0.2:8789/api/trained_wake_words/hey_subtlety.wake-bundle.json",
                    "esphome_json_url": "http://172.17.0.2:8789/api/trained_wake_words/hey_subtlety.esphome.json",
                }
            ],
        },
    )
    aioclient_mock.get(f"{TRAINER}/api/trained_wake_words/hey_subtlety.esphome.json", json=MANIFEST)
    aioclient_mock.get(f"{TRAINER}/api/trained_wake_words/hey_subtlety.tflite", content=model)


async def kitchen(hass, echoes, monkeypatch, *, fail: bool = False):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    reg = er.async_get(hass)
    sat_id = reg.async_get_or_create(
        "assist_satellite", "esphome", "02:00:00:00:00:01/0/assist_satellite/Assist satellite",
        device_id=echo.device_id,
    ).entity_id
    hass.states.async_set(sat_id, "idle")
    event_id = reg.async_get_or_create(
        "event", "esphome", "02:00:00:00:00:01/0/event/Wake model install", device_id=echo.device_id
    ).entity_id
    sat = FakeSatellite()
    monkeypatch.setattr(wake_trainer.WakeTrainer, "_satellite", lambda self, e: sat)
    installs: list[dict] = []
    deletes: list[str] = []

    @callback
    def install(call: ServiceCall) -> None:
        installs.append(dict(call.data))
        if fail:
            hass.states.async_set(event_id, f"2026-12-06T00:00:0{len(installs)}", {"event_type": "failed"})
            return
        sat.config.available_wake_words.append(
            AssistSatelliteWakeWord(call.data["name"], json.loads(call.data["manifest"])["wake_word"], ["en"])
        )
        hass.states.async_set(event_id, f"2026-12-06T00:00:0{len(installs)}", {"event_type": "installed"})

    @callback
    def delete(call: ServiceCall) -> None:
        deletes.append(call.data["name"])

    hass.services.async_register("esphome", "echo_kitchen_install_wake_model", install)
    hass.services.async_register("esphome", "echo_kitchen_delete_wake_model", delete)
    return echo, sat, installs, deletes


async def setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, title="LibreEcho", options={CONF_WAKE_TRAINER_URL: TRAINER})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN]["wake_trainer"]


async def test_new_versions_install_and_old_ones_go(hass, echoes, monkeypatch, aioclient_mock):
    echo, sat, installs, deletes = await kitchen(hass, echoes, monkeypatch)
    trainer = await setup(hass)
    switch = er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{echo.device_id}-wake_word_updates")
    assert switch is not None and hass.states.get(switch).state == "on"

    first = b"model one" * 200
    trainer_api(aioclient_mock, first)
    await trainer.async_check()
    sha = hashlib.sha256(first).hexdigest()
    v1 = f"hey_subtlety-{sha[:8]}"
    assert installs == [
        {
            "name": v1,
            "manifest": echo_manifest({**MANIFEST, "wake_word": f"Hey Subtlety ({sha[:8]})"}, v1),
            "model_url": f"{TRAINER}/api/trained_wake_words/hey_subtlety.tflite",
            "sha256": sha,
            "select": False,
        }
    ]
    assert sat.config.active_wake_words == [v1]

    # Nothing new: nothing sent.
    await trainer.async_check()
    assert len(installs) == 1

    # A hand-picked word is left alone until something newer arrives.
    await sat.async_set_configuration(AssistSatelliteConfiguration([], ["alexa"], 1))
    await trainer.async_check()
    assert sat.config.active_wake_words == ["alexa"]

    second = b"model two" * 200
    trainer_api(aioclient_mock, second)
    await trainer.async_check()
    v2 = f"hey_subtlety-{hashlib.sha256(second).hexdigest()[:8]}"
    assert installs[-1]["name"] == v2 and sat.config.active_wake_words == [v2]
    # v1 was not in use (alexa was) and is not the newest: removed. Alexa stays.
    assert deletes == [v1]

    sat.config.available_wake_words = [w for w in sat.config.available_wake_words if w.id != v1]
    third = b"model three" * 200
    trainer_api(aioclient_mock, third)
    await trainer.async_check()
    v3 = f"hey_subtlety-{hashlib.sha256(third).hexdigest()[:8]}"
    assert sat.config.active_wake_words == [v3]
    assert deletes == [v1], "the version just replaced is kept for going back"


async def test_switch_off_skips_the_echo(hass, echoes, monkeypatch, aioclient_mock):
    echo, sat, installs, _ = await kitchen(hass, echoes, monkeypatch)
    trainer = await setup(hass)
    switch = er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{echo.device_id}-wake_word_updates")
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    trainer_api(aioclient_mock, b"m" * 2000)
    await trainer.async_check()
    assert installs == [] and aioclient_mock.call_count == 0


async def test_failed_install_is_tried_again(hass, echoes, monkeypatch, aioclient_mock):
    _, sat, installs, _ = await kitchen(hass, echoes, monkeypatch, fail=True)
    trainer = await setup(hass)
    trainer_api(aioclient_mock, b"m" * 2000)
    await trainer.async_check()
    await trainer.async_check()
    assert len(installs) == 2 and sat.config.active_wake_words == ["alexa"]


async def test_trainer_down_changes_nothing(hass, echoes, monkeypatch, aioclient_mock):
    _, sat, installs, _ = await kitchen(hass, echoes, monkeypatch)
    trainer = await setup(hass)
    aioclient_mock.get(f"{TRAINER}/api/auto_train", status=502)
    await trainer.async_check()
    assert installs == [] and trainer.last_error and "192.168.1.127" in trainer.last_error


async def test_no_trainer_no_switch(hass, echoes, setup_integration):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    hass.services.async_register("esphome", "echo_kitchen_install_wake_model", lambda call: None)
    await setup_integration()
    assert hass.data[DOMAIN]["wake_trainer"] is None
    assert er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{echo.device_id}-wake_word_updates") is None


async def test_whole_model_is_hashed_when_it_arrives_in_parts(hass, monkeypatch):
    """A model that arrives over several reads is hashed whole, as the Echo hashes it."""
    import asyncio
    from unittest.mock import MagicMock

    from aiohttp.streams import StreamReader
    from yarl import URL

    model = bytes(range(256)) * 600
    stream = StreamReader(MagicMock(_reading_paused=False), limit=2**16)

    async def arrive() -> None:
        for start in range(0, len(model), 10000):
            stream.feed_data(model[start : start + 10000])
            await asyncio.sleep(0)
        stream.feed_eof()

    class Response:
        url = URL(f"{TRAINER}/api/wake_word_library/hey_subtlety/runs/1/artifacts/hey_subtlety.tflite")
        content = stream

        def raise_for_status(self) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None:
            pass

    session = MagicMock()
    session.get = MagicMock(return_value=Response())
    monkeypatch.setattr(wake_trainer, "async_get_clientsession", lambda hass: session)
    trainer = wake_trainer.WakeTrainer(hass, TRAINER, None)
    feeder = asyncio.create_task(arrive())
    body, final = await trainer._get_final(f"{TRAINER}/api/trained_wake_words/hey_subtlety.tflite")
    await feeder
    assert body == model
    assert final.endswith("/runs/1/artifacts/hey_subtlety.tflite")


async def test_the_runs_own_model_url_is_preferred(hass, echoes, monkeypatch, aioclient_mock):
    echo, sat, installs, deletes = await kitchen(hass, echoes, monkeypatch)
    trainer = await setup(hass)
    model = b"run model" * 200
    trainer_api(aioclient_mock, b"some other file" * 200)
    run = "/api/wake_word_library/hey_subtlety/runs/7/artifacts/hey_subtlety.tflite"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{TRAINER}/api/auto_train", json={"config": {"wake_phrase": "Hey Subtlety"}})
    aioclient_mock.get(
        f"{TRAINER}/api/trained_wake_words/catalog",
        json={
            "wake_words": [
                {
                    "key": "hey_subtlety",
                    "esphome_json_url": "http://172.17.0.2:8789/api/trained_wake_words/hey_subtlety.esphome.json",
                    "model_url": f"http://172.17.0.2:8789{run}",
                }
            ]
        },
    )
    aioclient_mock.get(f"{TRAINER}/api/trained_wake_words/hey_subtlety.esphome.json", json=MANIFEST)
    aioclient_mock.get(f"{TRAINER}{run}", content=model)
    await trainer.async_check()
    assert installs[0]["model_url"] == f"{TRAINER}{run}"
    assert installs[0]["sha256"] == hashlib.sha256(model).hexdigest()
