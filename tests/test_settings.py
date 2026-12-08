"""Household settings: one value per setting for every Echo, with own values."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.libreecho import settings as settings_module
from custom_components.libreecho.const import DOMAIN
from custom_components.libreecho.settings import BY_ID, from_state

DEFAULTS: dict[str, Any] = {
    "ducking_level": 25.0,
    "listen_tone": True,
    "idle_light": "Indicator",
    "equalizer": "Flat",
    "equalizer_bass": 0.0,
    "do_not_disturb_start": "22:00:00",
    "bluetooth_proxy": False,
    "ha_wake_word": "Okay Nabu",
    "auto_restart_for_updates": True,
    "auto_restart_when": "During Do not disturb",
    "auto_restart_idle_time": 30.0,
}
STATES = {True: "on", False: "off"}


@dataclass
class SetEcho:
    """A fake Echo with setting entities."""

    hass: HomeAssistant
    device_id: str
    mac: str
    entities: dict[str, str] = field(default_factory=dict)
    calls: list[tuple[str, Any]] = field(default_factory=list)
    refuse: bool = False

    def report(self, setting_id: str, value: Any) -> None:
        """The Echo reports a value (changed on it, or after a write)."""
        attrs: dict[str, Any] = {}
        setting = BY_ID[setting_id]
        if setting.domain == "select":
            attrs["options"] = list(setting.options) or ["Okay Nabu", "Hey Jarvis"]
        if setting.domain == "number":
            attrs.update(min=setting.min, max=setting.max, step=setting.step)
        state = STATES.get(value, value) if isinstance(value, bool) else str(value)
        self.hass.states.async_set(self.entities[setting_id], state, attrs)

    def offline(self) -> None:
        for entity_id in self.entities.values():
            self.hass.states.async_set(entity_id, "unavailable")

    def value(self, setting_id: str) -> Any:
        return from_state(BY_ID[setting_id], self.hass.states.get(self.entities[setting_id]))


class Household:
    """Adds fake Echos with settings; answers the integration's writes."""

    def __init__(self, hass: HomeAssistant, echoes) -> None:
        self.hass = hass
        self.echoes = echoes
        self.by_entity: dict[str, tuple[SetEcho, str]] = {}

        @callback
        def write(call: ServiceCall) -> None:
            echo, setting_id = self.by_entity[call.data["entity_id"]]
            echo.calls.append((setting_id, call.data["value"]))
            if not echo.refuse:
                echo.report(setting_id, call.data["value"])

        hass.services.async_register("libreecho_test", "set", write)

    async def add(self, node: str, mac: str, values: dict[str, Any] | None = None, *, online: bool = True) -> SetEcho:
        fake = await self.echoes.add(node, mac, room=None, room_eq=False)
        echo = SetEcho(self.hass, fake.device_id, mac)
        device = dr.async_get(self.hass).async_get(fake.device_id)
        entry = self.hass.config_entries.async_get_entry(device.config_entry_id)
        reg = er.async_get(self.hass)
        values = {**DEFAULTS, **(values or {})}
        for setting_id in values:
            setting = BY_ID[setting_id]
            unique_id = (
                f"{mac}-{setting.object_id}" if setting.ha_select
                else f"{mac}/0/{setting.domain}/{setting.object_id}"
            )
            entity_id = reg.async_get_or_create(
                setting.domain, "esphome", unique_id, config_entry=entry, device_id=fake.device_id
            ).entity_id
            echo.entities[setting_id] = entity_id
            self.by_entity[entity_id] = (echo, setting_id)
        if online:
            for setting_id, value in values.items():
                echo.report(setting_id, value)
        else:
            echo.offline()
        await self.hass.async_block_till_done()
        return echo


@pytest.fixture
async def house(hass, echoes, monkeypatch) -> Household:
    monkeypatch.setattr(settings_module, "WRITE_TIMEOUT", 0.05)
    monkeypatch.setattr(
        settings_module, "_service_for", lambda setting, value: ("libreecho_test", "set", {"value": value})
    )
    return Household(hass, echoes)


def sync(hass):
    return hass.data[DOMAIN]["settings"]


async def settle(hass) -> None:
    for _ in range(3):
        await hass.async_block_till_done()


async def test_first_run_changes_nothing_and_keeps_differences_as_own(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:01:01", {"ducking_level": 40})
    b = await house.add("echo-b", "02:00:00:00:01:02", {"ducking_level": 25})
    await setup_integration()
    await settle(hass)
    s = sync(hass)
    assert s.household["ducking_level"] == 40.0, "the first Echo by name gives the household its value"
    assert s.echoes[b.device_id]["own"] == {"ducking_level": 25.0}
    assert s.echoes[a.device_id]["own"] == {}
    assert a.calls == [] and b.calls == []


async def test_household_change_reaches_followers_and_offline_echo_later(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:02:01")
    b = await house.add("echo-b", "02:00:00:00:02:02", {"idle_light": "Off"})
    c = await house.add("echo-c", "02:00:00:00:02:03")
    await setup_integration()
    await settle(hass)
    c.offline()
    await settle(hass)

    sync(hass).async_set_household("idle_light", "Always on")
    await settle(hass)
    assert a.calls == [("idle_light", "Always on")]
    assert b.calls == [], "b keeps its own value"
    assert b.value("idle_light") == "Off"
    assert c.calls == []
    assert sync(hass).echoes[a.device_id]["own"] == {}, "our own write is not a change on the Echo"

    c.report("idle_light", "Indicator")  # back online with the old value
    await settle(hass)
    assert c.calls == [("idle_light", "Always on")]
    assert c.value("idle_light") == "Always on"


async def test_change_on_an_echo_becomes_its_own(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:03:01")
    b = await house.add("echo-b", "02:00:00:00:03:02")
    await setup_integration()
    await settle(hass)
    b.report("ducking_level", 60)
    await settle(hass)
    s = sync(hass)
    assert s.echoes[b.device_id]["own"] == {"ducking_level": 60.0}
    assert s.household["ducking_level"] == 25.0
    assert a.calls == [] and b.calls == []

    s.async_set_household("ducking_level", 30)
    await settle(hass)
    assert a.value("ducking_level") == 30.0 and b.value("ducking_level") == 60.0

    s.async_follow(b.device_id, "ducking_level")
    await settle(hass)
    assert b.calls == [("ducking_level", 30.0)]
    assert s.echoes[b.device_id]["own"] == {}


async def test_reconnect_with_a_difference_household_wins(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:04:01")
    await setup_integration()
    await settle(hass)
    a.offline()
    await settle(hass)
    a.report("listen_tone", False)  # changed while away from Home Assistant
    await settle(hass)
    assert a.calls == [("listen_tone", True)]
    assert sync(hass).echoes[a.device_id]["own"] == {}


async def test_new_echo_follows_the_household(hass, house, setup_integration):
    await house.add("echo-a", "02:00:00:00:05:01", {"ducking_level": 40})
    await setup_integration()
    await settle(hass)
    new = await house.add("echo-new", "02:00:00:00:05:02", {"ducking_level": 10, "idle_light": "Off"})
    await settle(hass)
    assert ("ducking_level", 40.0) in new.calls and ("idle_light", "Indicator") in new.calls
    assert sync(hass).echoes[new.device_id]["own"] == {}


async def test_new_echo_offline_at_first_gets_it_on_connect(hass, house, setup_integration):
    await house.add("echo-a", "02:00:00:00:05:11", {"ducking_level": 40})
    await setup_integration()
    await settle(hass)
    new = await house.add("echo-new", "02:00:00:00:05:12", online=False)
    await settle(hass)
    assert new.calls == []
    new.report("ducking_level", 10)
    await settle(hass)
    assert new.calls == [("ducking_level", 40.0)]


async def test_own_value_for_one_echo(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:06:01")
    b = await house.add("echo-b", "02:00:00:00:06:02")
    await setup_integration()
    await settle(hass)
    sync(hass).async_set_own(b.device_id, "do_not_disturb_start", "23:30")
    await settle(hass)
    assert b.calls == [("do_not_disturb_start", "23:30:00")]
    assert a.calls == []
    assert sync(hass).echoes[b.device_id]["own"] == {"do_not_disturb_start": "23:30:00"}


async def test_refused_write_does_not_become_own(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:07:01")
    await setup_integration()
    await settle(hass)
    a.refuse = True
    sync(hass).async_set_household("ducking_level", 50)
    await settle(hass)
    assert a.calls == [("ducking_level", 50.0)]
    assert sync(hass).echoes[a.device_id]["own"] == {}
    snap = sync(hass).snapshot()
    [echo] = snap["echoes"]
    assert "ducking_level" in echo["pending"]


async def test_eq_bands_only_while_custom(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:08:01")
    b = await house.add("echo-b", "02:00:00:00:08:02", {"equalizer_bass": 3})  # Flat: bands are the preset's
    await setup_integration()
    await settle(hass)
    s = sync(hass)
    assert s.echoes[b.device_id]["own"] == {}
    s.async_set_household("equalizer_bass", 2)
    await settle(hass)
    assert a.calls == [] and b.calls == [], "bands are not sent while the equalizer is not Custom"
    s.async_set_household("equalizer", "Custom")
    await settle(hass)
    assert a.calls == [("equalizer", "Custom"), ("equalizer_bass", 2.0)]
    assert b.calls == [("equalizer", "Custom"), ("equalizer_bass", 2.0)]


async def test_wake_word_not_offered_is_skipped(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:09:01")
    await setup_integration()
    await settle(hass)
    sync(hass).async_set_household("ha_wake_word", "Hey Subtlety")
    await settle(hass)
    assert a.calls == []
    sync(hass).async_set_household("ha_wake_word", "Hey Jarvis")
    await settle(hass)
    assert a.calls == [("ha_wake_word", "Hey Jarvis")]


async def test_settings_that_restart_the_echo_go_last(hass, house, setup_integration):
    await house.add("echo-a", "02:00:00:00:10:01")
    await setup_integration()
    await settle(hass)
    new = await house.add("echo-b", "02:00:00:00:10:02", {"bluetooth_proxy": True, "listen_tone": False})
    await settle(hass)
    assert [c[0] for c in new.calls][-1] == "bluetooth_proxy"


async def test_set_setting_action(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:11:01")
    b = await house.add("echo-b", "02:00:00:00:11:02")
    await setup_integration()
    await settle(hass)
    await hass.services.async_call(DOMAIN, "set_setting", {"setting": "listen_tone", "value": "off"}, blocking=True)
    await settle(hass)
    assert a.value("listen_tone") is False and b.value("listen_tone") is False
    await hass.services.async_call(
        DOMAIN, "set_setting", {"setting": "listen_tone", "value": True, "device_id": b.device_id}, blocking=True
    )
    await settle(hass)
    assert sync(hass).echoes[b.device_id]["own"] == {"listen_tone": True}
    await hass.services.async_call(
        DOMAIN, "set_setting",
        {"setting": "listen_tone", "device_id": [b.device_id], "follow_household": True}, blocking=True,
    )
    await settle(hass)
    assert b.value("listen_tone") is False
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_setting", {"setting": "ducking_level", "value": 400}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_setting", {"setting": "idle_light", "value": "Disco"}, blocking=True)


async def test_store_survives_a_restart(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:12:01")
    b = await house.add("echo-b", "02:00:00:00:12:02", {"ducking_level": 70})
    entry = await setup_integration()
    await settle(hass)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    s = sync(hass)
    assert s.echoes[b.device_id]["own"] == {"ducking_level": 70.0}
    assert a.calls == [] and b.calls == []


async def test_settings_commands(hass, house, setup_integration, hass_ws_client, hass_read_only_access_token):
    a = await house.add("echo-a", "02:00:00:00:13:01")
    b = await house.add("echo-b", "02:00:00:00:13:02", {"idle_light": "Off", "speaker_boost": "+3 dB"})
    await setup_integration()
    await settle(hass)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "libreecho/settings/state"})
    snap = (await client.receive_json())["result"]
    assert [e["name"] for e in snap["echoes"]] == ["Echo A", "Echo B"]
    [eb] = [e for e in snap["echoes"] if e["device_id"] == b.device_id]
    assert eb["own"] == {"idle_light": "Off"}
    assert "speaker_boost" not in eb["missing"] and "speaker_boost" in snap["echoes"][0]["missing"]
    idle = next(s for s in snap["settings"] if s["id"] == "idle_light")
    assert idle["household"] == "Indicator" and idle["options"] == ["Off", "Indicator", "Always on"]

    await client.send_json_auto_id({"type": "libreecho/settings/copy_from", "device_id": b.device_id})
    snap = (await client.receive_json())["result"]
    await settle(hass)
    assert sync(hass).household["idle_light"] == "Off"
    assert a.value("idle_light") == "Off"

    await client.send_json_auto_id(
        {"type": "libreecho/settings/set", "setting": "ducking_level", "value": 35, "device_id": a.device_id}
    )
    assert (await client.receive_json())["success"]
    await client.send_json_auto_id({"type": "libreecho/settings/follow"})
    assert (await client.receive_json())["success"]
    await settle(hass)
    assert a.value("ducking_level") == 25.0
    await client.send_json_auto_id({"type": "libreecho/settings/set", "setting": "nope", "value": 1})
    assert not (await client.receive_json())["success"]

    reader = await hass_ws_client(hass, hass_read_only_access_token)
    await reader.send_json_auto_id({"type": "libreecho/settings/state"})
    assert not (await reader.receive_json())["success"]


async def test_entities_are_found_by_object_id(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:14:01")
    reg = er.async_get(hass)
    entry = reg.async_get(a.entities["ducking_level"])
    # The old unique id shape with the DND ring's original object id.
    old = reg.async_get_or_create(
        "select", "esphome", f"{a.mac}-select-do_not_disturb_ring",
        config_entry=hass.config_entries.async_get_entry(entry.config_entry_id), device_id=a.device_id,
    )
    found = settings_module.echo_setting_entities(er.async_entries_for_device(reg, a.device_id))
    assert found["ring_while_quiet"] == old.entity_id
    assert found["ha_wake_word"] == a.entities["ha_wake_word"]
    assert found["do_not_disturb_start"] == a.entities["do_not_disturb_start"]


def test_every_setting_says_what_it_does():
    from custom_components.libreecho.options import OPTIONS
    from custom_components.libreecho.settings import HELP, SETTINGS

    assert {s.id for s in SETTINGS} == set(HELP)
    assert all(HELP[s.id].strip() for s in SETTINGS)
    assert all(o.help.strip() for o in OPTIONS)


async def test_restart_for_updates_follows_the_household(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:0a:01")
    b = await house.add("echo-b", "02:00:00:00:0a:02")
    await setup_integration()
    await settle(hass)
    assert BY_ID["auto_restart_when"].options == ("When idle", "During Do not disturb")
    sync(hass).async_set_household("auto_restart_when", "When idle")
    sync(hass).async_set_household("auto_restart_idle_time", 15)
    await settle(hass)
    for echo in (a, b):
        assert ("auto_restart_when", "When idle") in echo.calls
        assert ("auto_restart_idle_time", 15.0) in echo.calls
        assert echo.value("auto_restart_when") == "When idle"


async def test_music_style_is_a_household_setting(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:20:01", {"music_style": "Lively"})
    await setup_integration()
    await settle(hass)

    sync(hass).async_set_household("music_style", "Tide")
    await settle(hass)
    assert a.calls == [("music_style", "Tide")]
    assert a.value("music_style") == "Tide"


async def test_managed_settings_are_hidden_from_device_pages(hass, house, setup_integration, hass_ws_client):
    a = await house.add("echo-a", "02:00:00:00:30:01")
    reg = er.async_get(hass)
    other = reg.async_get_or_create(
        "switch", "esphome", f"{a.mac}/0/switch/Do not disturb",
        config_entry=hass.config_entries.async_get_entry(reg.async_get(a.entities["ducking_level"]).config_entry_id),
        device_id=a.device_id,
    )
    await setup_integration()
    await settle(hass)
    hidden = er.RegistryEntryHider.INTEGRATION
    assert all(reg.async_get(e).hidden_by == hidden for e in a.entities.values())
    assert reg.async_get(other.entity_id).hidden_by is None, "only the settings this tab manages"
    # Still settable.
    sync(hass).async_set_household("idle_light", "Off")
    await settle(hass)
    assert a.value("idle_light") == "Off"

    # Shown again by a person: stays shown, even after a reload.
    reg.async_update_entity(a.entities["ducking_level"], hidden_by=None)
    await settle(hass)
    entry = hass.config_entries.async_entries("libreecho")[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert reg.async_get(a.entities["ducking_level"]).hidden_by is None
    assert reg.async_get(a.entities["listen_tone"]).hidden_by == hidden

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "libreecho/settings/hide", "hide": False})
    reply = await client.receive_json()
    assert reply["success"] and reply["result"]["hide"] is False
    assert all(reg.async_get(e).hidden_by is None for e in a.entities.values())
    await client.send_json_auto_id({"type": "libreecho/settings/hide", "hide": True})
    assert (await client.receive_json())["success"]
    assert reg.async_get(a.entities["listen_tone"]).hidden_by == hidden


async def test_hidden_by_a_person_is_left_alone(hass, house, setup_integration):
    a = await house.add("echo-a", "02:00:00:00:31:01")
    reg = er.async_get(hass)
    reg.async_update_entity(a.entities["listen_tone"], hidden_by=er.RegistryEntryHider.USER)
    await setup_integration()
    await settle(hass)
    sync(hass).async_set_hide(False)
    assert reg.async_get(a.entities["listen_tone"]).hidden_by == er.RegistryEntryHider.USER
