"""Room EQ websocket commands, the sidebar page and its static files."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.libreecho.const import ROOM_EQ_SWEEP
from custom_components.libreecho.room_eq import filters_to_list, list_to_filters
from custom_components.libreecho import room_eq

from .conftest import FILTERS


async def ws(client, msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_devices_lists_echoes(hass, echoes, setup_integration, hass_ws_client):
    tuned = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    old = await echoes.add("echo-old", "02:00:00:00:00:02", room_eq=False)
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/devices"})
    assert res["success"]
    assert [(d["device_id"], d["room_eq"], d["ident"]) for d in res["result"]] == [
        (tuned.device_id, True, True),
        (old.device_id, False, False),
    ]


async def test_devices_carry_their_room(hass, echoes, setup_integration, hass_ws_client):
    from homeassistant.helpers import area_registry as ar

    area = ar.async_get(hass).async_create("Kitchen")
    await echoes.add("echo-kitchen", "02:00:00:00:00:01", area_id=area.id)
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/devices"})
    assert res["result"][0]["area"] == "Kitchen"


async def test_ident_chimes_every_echo_in_its_slot(
    hass, echoes, setup_integration, hass_ws_client
):
    a = await echoes.add("echo-a", "02:00:00:00:00:01")
    b = await echoes.add("echo-b", "02:00:00:00:00:02")
    old = await echoes.add("echo-c", "02:00:00:00:00:03", ident=False)
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(
        client,
        {
            "type": "libreecho/room_eq/ident",
            "device_ids": [b.device_id, old.device_id, a.device_id],
        },
    )
    assert res["success"], res
    assert res["result"] == {"asked": 2, "skipped": 1}
    assert b.ident_calls == [{"slot": 0, "slots": 3}]
    assert a.ident_calls == [{"slot": 2, "slots": 3}]


@pytest.mark.parametrize("count", [0, 9])
async def test_ident_refuses_more_than_eight(
    hass, echoes, setup_integration, hass_ws_client, count
):
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(
        client,
        {"type": "libreecho/room_eq/ident", "device_ids": [f"d{i}" for i in range(count)]},
    )
    assert not res["success"]


async def test_ident_unknown_echo(hass, echoes, setup_integration, hass_ws_client):
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/room_eq/ident", "device_ids": ["nope"]})
    assert res["error"]["code"] == "not_found"


async def test_state_reads_the_entities(hass, echoes, setup_integration, hass_ws_client):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/room_eq/state", "device_id": echo.device_id})
    assert res["success"]
    assert res["result"] == {
        "enabled": True,
        "filters": [
            {"frequency": 63.0, "q": 4.5, "gain_db": -6.5},
            {"frequency": 118.5, "q": 2.0, "gain_db": -3.0},
        ],
        "sweep": ROOM_EQ_SWEEP,
        "owner_eq": None,
        "voicing_volume": None,
    }


async def test_state_says_the_volume_the_sweep_plays_at(hass, echoes, setup_integration, hass_ws_client):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    reg = er.async_get(hass)
    entry_id = reg.async_get(echo.switch_entity).config_entry_id
    ids = {
        name: reg.async_get_or_create(
            "number", "esphome", f"02:00:00:00:00:01/0/number/{name}",
            config_entry=hass.config_entries.async_get_entry(entry_id), device_id=echo.device_id,
        ).entity_id
        for name in ("Volume", "Reply volume")
    }
    await setup_integration()
    client = await hass_ws_client(hass)

    async def volume():
        res = await ws(client, {"type": "libreecho/room_eq/state", "device_id": echo.device_id})
        return res["result"]["voicing_volume"]

    hass.states.async_set(ids["Volume"], "70")
    hass.states.async_set(ids["Reply volume"], "unavailable")
    assert await volume() == 70  # no reply volume: the master volume
    hass.states.async_set(ids["Reply volume"], "45")
    assert await volume() == 45  # the sweep is a reply-class sound


async def test_state_when_echo_disconnected(hass, echoes, setup_integration, hass_ws_client):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    hass.states.async_set(echo.switch_entity, "unavailable")
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/room_eq/state", "device_id": echo.device_id})
    assert not res["success"] and "not connected" in res["error"]["message"]


async def test_old_firmware_is_explained(hass, echoes, setup_integration, hass_ws_client):
    echo = await echoes.add("echo-old", "02:00:00:00:00:02", room_eq=False)
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/room_eq/state", "device_id": echo.device_id})
    assert not res["success"] and "firmware" in res["error"]["message"]


async def test_sweep_and_stop(hass, echoes, setup_integration, hass_ws_client):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/room_eq/sweep", "device_id": echo.device_id, "repeats": 10})
    assert res["success"] and res["result"] == {"playing": True, "repeats": 10}
    await ws(client, {"type": "libreecho/room_eq/sweep", "device_id": echo.device_id, "repeats": 0})
    assert echo.sweep_calls == [10, 0]
    res = await ws(client, {"type": "libreecho/room_eq/sweep", "device_id": echo.device_id, "repeats": 17})
    assert not res["success"]
    assert echo.sweep_calls == [10, 0]


async def test_apply_filters_and_switch(hass, echoes, setup_integration, hass_ws_client):
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {
        "type": "libreecho/room_eq/apply", "device_id": echo.device_id, "enabled": True,
        "filters": [{"frequency": 52.64, "q": 4.666, "gain_db": -7.84}],
    })
    assert res["success"]
    assert echo.eq_calls[-1] == {"filters": "52.6,4.67,-7.8", "enabled": 1}
    assert res["result"]["filters"] == [{"frequency": 52.6, "q": 4.67, "gain_db": -7.8}]
    # The switch alone keeps the measured filters.
    res = await ws(client, {"type": "libreecho/room_eq/apply", "device_id": echo.device_id, "enabled": False})
    assert echo.eq_calls[-1] == {"filters": "52.6,4.67,-7.8", "enabled": 0}
    assert res["result"]["enabled"] is False


@pytest.mark.parametrize(
    "bad",
    [
        [{"frequency": 10, "q": 1, "gain_db": -3}],
        [{"frequency": 100, "q": 20, "gain_db": -3}],
        [{"frequency": 100, "q": 1, "gain_db": 9}],
        [{"frequency": 100, "q": 1}],
        [{"frequency": 100, "q": 1, "gain_db": -1}] * 9,
    ],
)
async def test_apply_refuses_what_the_echo_would(hass, echoes, setup_integration, hass_ws_client, bad):
    # A malformed ESPHome action makes the Echo drop HA's connection, so
    # nothing out of range may reach it.
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    await setup_integration()
    client = await hass_ws_client(hass)
    res = await ws(client, {"type": "libreecho/room_eq/apply", "device_id": echo.device_id, "filters": bad})
    assert not res["success"]
    assert echo.eq_calls == []


async def test_commands_need_admin(hass, echoes, setup_integration, hass_ws_client, hass_read_only_access_token):
    await echoes.add("echo-kitchen", "02:00:00:00:00:01")
    await setup_integration()
    client = await hass_ws_client(hass, hass_read_only_access_token)
    res = await ws(client, {"type": "libreecho/devices"})
    assert not res["success"] and res["error"]["code"] == "unauthorized"


async def test_panel_and_static_files(hass, echoes, setup_integration, hass_client):
    entry = await setup_integration()
    panels = hass.data["frontend_panels"]
    # One sidebar entry with a tab per page.
    assert "libreecho-room-eq" not in panels and "libreecho-voices" not in panels
    panel = panels["libreecho"]
    assert panel.require_admin
    assert panel.sidebar_title == "LibreEcho"
    # Served from an address that changes with the files, so browsers never
    # run an old cached panel after an update.
    base = f"/libreecho_static_v/{room_eq.frontend_version()}"
    assert panel.config["_panel_custom"]["module_url"] == f"{base}/panel.js"
    pages = panel.config["pages"]
    assert [p["id"] for p in pages] == ["room-eq", "voices", "history", "alarms", "settings", "memory-memories", "plugins"]
    assert all(p["page"].startswith(f"{base}/") for p in pages)
    client = await hass_client()
    for name in ("panel.js", "voices.html", "memories.html"):
        res = await client.get(f"{base}/{name}")
        assert res.status == 200, name
    for name in ("panel.js", "room-eq.html", "ha-room-eq.js", "room-eq.js", "room-eq-dsp.js", "room-eq.css", "auth.css", "mark.svg", "voices.html", "voices.js", "history.html", "history.js", "plugins.html", "plugins.js", "settings.html", "settings.js", "alarms.html", "alarms.js", "alarm.wav"):
        res = await client.get(f"/libreecho_static/{name}")
        assert res.status == 200, name
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert "libreecho" not in panels
    # Set up again after unload: the page comes back.
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert "libreecho" in panels


def test_compact_list_round_trip():
    assert list_to_filters(FILTERS) == [
        {"frequency": 63.0, "q": 4.5, "gain_db": -6.5},
        {"frequency": 118.5, "q": 2.0, "gain_db": -3.0},
    ]
    assert filters_to_list(list_to_filters(FILTERS)) == FILTERS
    assert filters_to_list([{"frequency": 40, "q": 1, "gain_db": -0.04}]) == "40.0,1.00,0.0"
    assert list_to_filters("") == [] and list_to_filters("junk") == []
