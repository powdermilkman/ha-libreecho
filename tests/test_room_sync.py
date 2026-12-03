"""Room sync between the Echo's Room entity and the device's area."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, issue_registry as ir

from custom_components.libreecho.const import DOMAIN
from custom_components.libreecho.rooms import echo_room_name


def issue(hass: HomeAssistant, kind: str, device_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{kind}_{device_id}")


def area_of(hass: HomeAssistant, device_id: str) -> str | None:
    return dr.async_get(hass).async_get(device_id).area_id


async def test_existing_area_is_sent_to_the_echo(hass, echoes, setup_integration):
    kitchen = ar.async_get(hass).async_create("Kitchen")
    echo = await echoes.add("echo-kitchen", "02:00:00:00:00:01", room="", area_id=kitchen.id)
    await setup_integration()
    assert echo.room_calls == ["Kitchen"]
    assert hass.states.get(echo.room_entity).state == "Kitchen"


async def test_area_wins_at_start_when_both_are_set(hass, echoes, setup_integration):
    kitchen = ar.async_get(hass).async_create("Kitchen")
    echo = await echoes.add("echo-a", "02:00:00:00:00:01", room="Den", area_id=kitchen.id)
    await setup_integration()
    assert echo.room_calls == ["Kitchen"]
    assert area_of(hass, echo.device_id) == kitchen.id


async def test_echo_room_places_a_device_without_area(hass, echoes, setup_integration):
    office = ar.async_get(hass).async_create("Office")
    echo = await echoes.add("echo-b", "02:00:00:00:00:02", room="office")
    await setup_integration()
    assert area_of(hass, echo.device_id) == office.id
    # The Echo then takes the area's exact spelling, and nothing loops.
    assert echo.room_calls == ["Office"]


async def test_alias_matches(hass, echoes, setup_integration):
    lounge = ar.async_get(hass).async_create("Living room", aliases={"Lounge"})
    echo = await echoes.add("echo-c", "02:00:00:00:00:03", room="Lounge")
    await setup_integration()
    assert area_of(hass, echo.device_id) == lounge.id


async def test_area_change_in_ha_reaches_the_echo(hass, echoes, setup_integration):
    reg = ar.async_get(hass)
    kitchen, den = reg.async_create("Kitchen"), reg.async_create("Den")
    echo = await echoes.add("echo-d", "02:00:00:00:00:04", area_id=kitchen.id)
    await setup_integration()
    dr.async_get(hass).async_update_device(echo.device_id, area_id=den.id)
    await hass.async_block_till_done()
    assert echo.room_calls == ["Kitchen", "Den"]


async def test_area_rename_reaches_the_echo(hass, echoes, setup_integration):
    reg = ar.async_get(hass)
    kitchen = reg.async_create("Kitchen")
    echo = await echoes.add("echo-e", "02:00:00:00:00:05", area_id=kitchen.id)
    await setup_integration()
    reg.async_update(kitchen.id, name="Big kitchen")
    await hass.async_block_till_done()
    assert echo.room_calls[-1] == "Big kitchen"


async def test_room_change_on_echo_moves_the_device(hass, echoes, setup_integration):
    reg = ar.async_get(hass)
    kitchen, den = reg.async_create("Kitchen"), reg.async_create("Den")
    echo = await echoes.add("echo-f", "02:00:00:00:00:06", area_id=kitchen.id)
    await setup_integration()
    echo.set_room("Den")
    await hass.async_block_till_done()
    assert area_of(hass, echo.device_id) == den.id
    assert echo.room_calls == ["Kitchen"]  # Den came from the Echo; not sent back.


async def test_unknown_room_raises_a_fixable_issue(hass, echoes, setup_integration):
    echo = await echoes.add("echo-g", "02:00:00:00:00:07", room="Attic")
    await setup_integration()
    found = issue(hass, "unknown_room", echo.device_id)
    assert found is not None and found.is_fixable
    assert found.translation_placeholders == {"name": "Echo G", "room": "Attic"}
    assert area_of(hass, echo.device_id) is None
    # Once the area exists and the Echo reports the room again, it is placed.
    attic = ar.async_get(hass).async_create("Attic")
    echo.set_room("attic")
    await hass.async_block_till_done()
    assert area_of(hass, echo.device_id) == attic.id
    assert issue(hass, "unknown_room", echo.device_id) is None


async def test_no_room_and_no_area_asks(hass, echoes, setup_integration):
    echo = await echoes.add("echo-h", "02:00:00:00:00:08", room="")
    await setup_integration()
    assert issue(hass, "choose_room", echo.device_id) is not None
    den = ar.async_get(hass).async_create("Den")
    dr.async_get(hass).async_update_device(echo.device_id, area_id=den.id)
    await hass.async_block_till_done()
    assert issue(hass, "choose_room", echo.device_id) is None
    assert echo.room_calls == ["Den"]


async def test_unknown_state_waits_for_the_echo(hass, echoes, setup_integration):
    echo = await echoes.add("echo-i", "02:00:00:00:00:09", room="")
    hass.states.async_set(echo.room_entity, "unavailable")
    await setup_integration()
    assert issue(hass, "choose_room", echo.device_id) is None
    office = ar.async_get(hass).async_create("Office")
    echo.set_room("Office")
    await hass.async_block_till_done()
    assert area_of(hass, echo.device_id) == office.id


async def test_old_firmware_without_room_entity(hass, echoes, setup_integration):
    echo = await echoes.add("echo-j", "02:00:00:00:00:0a", room=None, room_eq=False)
    await setup_integration()
    found = issue(hass, "old_firmware", echo.device_id)
    assert found is not None and not found.is_fixable


async def test_other_esphome_devices_are_ignored(hass, echoes, setup_integration):
    other = await echoes.add("plug", "02:00:00:00:00:0b", room="", manufacturer="espressif")
    await setup_integration()
    assert issue(hass, "choose_room", other.device_id) is None
    assert other.room_calls == []


async def test_echo_added_later_is_synced(hass, echoes, setup_integration):
    await setup_integration()
    kitchen = ar.async_get(hass).async_create("Kitchen")
    echo = await echoes.add("echo-k", "02:00:00:00:00:0c", area_id=kitchen.id)
    await hass.async_block_till_done()
    assert echo.room_calls == ["Kitchen"]


async def test_unload_stops_syncing(hass, echoes, setup_integration):
    reg = ar.async_get(hass)
    kitchen, den = reg.async_create("Kitchen"), reg.async_create("Den")
    echo = await echoes.add("echo-l", "02:00:00:00:00:0d", area_id=kitchen.id)
    entry = await setup_integration()
    assert await hass.config_entries.async_unload(entry.entry_id)
    dr.async_get(hass).async_update_device(echo.device_id, area_id=den.id)
    await hass.async_block_till_done()
    assert echo.room_calls == ["Kitchen"]


def test_echo_room_name_fits_the_echo():
    assert echo_room_name("Kitchen") == "Kitchen"
    assert echo_room_name('Kid\'s "den"\\') == "Kid's den"
    assert echo_room_name("Two\nlines") == "Two lines"
    long = "Ä" * 30  # 60 bytes
    assert echo_room_name(long) == "Ä" * 24
    assert len(echo_room_name("x" * 60).encode()) == 48


async def test_area_changed_while_the_echo_was_away_wins(hass, echoes, setup_integration):
    reg = ar.async_get(hass)
    kitchen, den = reg.async_create("Kitchen"), reg.async_create("Den")
    echo = await echoes.add("echo-m", "02:00:00:00:00:0e", room="Kitchen", area_id=kitchen.id)
    await setup_integration()
    hass.states.async_set(echo.room_entity, "unavailable")
    dr.async_get(hass).async_update_device(echo.device_id, area_id=den.id)
    await hass.async_block_till_done()
    assert echo.room_calls == []
    echo.set_room("Kitchen")
    await hass.async_block_till_done()
    assert echo.room_calls == ["Den"]
    assert area_of(hass, echo.device_id) == den.id
