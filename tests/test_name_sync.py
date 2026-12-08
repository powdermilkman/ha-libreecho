"""The name given to an Echo in Home Assistant reaches the Echo."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr

from custom_components.libreecho.name_sync import hostname_for


def rename(hass, device_id: str, name: str | None) -> None:
    dr.async_get(hass).async_update_device(device_id, name_by_user=name)


def test_hostname_for_matches_the_firmware():
    assert hostname_for("Enrie's office echo") == "enries-office-echo"
    assert hostname_for("Enrie’s Office  Echo!") == "enries-office-echo"
    assert hostname_for("bedroom echo") == "bedroom-echo"
    assert hostname_for("Café bar") == "caf-bar"
    assert hostname_for("!!!") == ""
    assert len(hostname_for("x" * 80)) == 63


async def test_user_name_is_sent_at_start(hass, echoes, setup_integration):
    echo = await echoes.add("libreecho-529b", "38:f7:3d:af:52:9b", device_name="libreecho-529b")
    rename(hass, echo.device_id, "Enrie's office echo")
    await hass.async_block_till_done()
    await setup_integration()
    assert echo.name_calls == ["Enrie's office echo"]
    assert hass.states.get(echo.name_entity).state == "enries-office-echo"


async def test_rename_in_ha_reaches_the_echo(hass, echoes, setup_integration):
    echo = await echoes.add("libreecho-0001", "02:00:00:00:00:01", device_name="libreecho-0001")
    await setup_integration()
    assert echo.name_calls == []
    rename(hass, echo.device_id, "Kitchen Echo")
    await hass.async_block_till_done()
    assert echo.name_calls == ["Kitchen Echo"]
    # Same hostname again: nothing is sent.
    rename(hass, echo.device_id, "kitchen echo")
    await hass.async_block_till_done()
    assert echo.name_calls == ["Kitchen Echo"]


async def test_no_user_name_leaves_the_echo_alone(hass, echoes, setup_integration):
    echo = await echoes.add("libreecho-0001", "02:00:00:00:00:01", device_name="libreecho-0001")
    await setup_integration()
    rename(hass, echo.device_id, None)
    await hass.async_block_till_done()
    assert echo.name_calls == []


async def test_offline_echo_gets_the_name_when_it_returns(hass, echoes, setup_integration):
    echo = await echoes.add("libreecho-0001", "02:00:00:00:00:01", device_name="libreecho-0001")
    await setup_integration()
    hass.states.async_set(echo.name_entity, "unavailable")
    rename(hass, echo.device_id, "Den")
    await hass.async_block_till_done()
    assert echo.name_calls == []
    hass.states.async_set(echo.name_entity, "libreecho-0001")
    await hass.async_block_till_done()
    assert echo.name_calls == ["Den"]


async def test_old_firmware_without_name_entity(hass, echoes, setup_integration):
    echo = await echoes.add("libreecho-0001", "02:00:00:00:00:01")
    rename(hass, echo.device_id, "Den")
    await setup_integration()
    await hass.async_block_till_done()
    assert echo.name_calls == []
