"""Fixtures: a fake Echo as the ESPHome integration would have added it."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.libreecho.const import DOMAIN

FILTERS = "63.0,4.50,-6.5;118.5,2.00,-3.0"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""


@dataclass
class FakeEcho:
    """One fake Echo: device, entities and the calls made to it."""

    hass: HomeAssistant
    node: str
    mac: str
    device_id: str = ""
    room_entity: str = ""
    switch_entity: str = ""
    filters_entity: str = ""
    room_calls: list[str] = field(default_factory=list)
    eq_calls: list[dict[str, Any]] = field(default_factory=list)
    sweep_calls: list[int] = field(default_factory=list)
    ident_calls: list[dict[str, int]] = field(default_factory=list)
    name_entity: str = ""
    name_calls: list[str] = field(default_factory=list)

    def set_room(self, value: str) -> None:
        """The Echo reports a room (e.g. changed in its web UI)."""
        self.hass.states.async_set(self.room_entity, value)

    def set_eq(self, enabled: bool, filters: str) -> None:
        """The Echo reports its room EQ."""
        self.hass.states.async_set(self.switch_entity, "on" if enabled else "off")
        self.hass.states.async_set(self.filters_entity, filters)


class EchoFactory:
    """Creates fake Echos and the shared fake services."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.by_room_entity: dict[str, FakeEcho] = {}
        self.by_name_entity: dict[str, FakeEcho] = {}

        @callback
        def text_set_value(call: ServiceCall) -> None:
            ids = call.data["entity_id"]
            for entity_id in [ids] if isinstance(ids, str) else ids:
                if entity_id in self.by_name_entity:
                    from custom_components.libreecho.name_sync import hostname_for

                    echo = self.by_name_entity[entity_id]
                    echo.name_calls.append(call.data["value"])
                    hass.states.async_set(entity_id, hostname_for(call.data["value"]))
                    continue
                echo = self.by_room_entity[entity_id]
                echo.room_calls.append(call.data["value"])
                echo.set_room(call.data["value"])

        hass.services.async_register("text", "set_value", text_set_value)

    async def add(
        self,
        node: str,
        mac: str,
        *,
        room: str | None = "",
        room_eq: bool = True,
        ident: bool = True,
        area_id: str | None = None,
        manufacturer: str = "libreecho",
        device_name: str | None = None,
    ) -> FakeEcho:
        hass = self.hass
        entry = MockConfigEntry(domain="esphome", title=node, unique_id=mac)
        entry.add_to_hass(hass)
        entry.runtime_data = SimpleNamespace(device_info=SimpleNamespace(name=node))
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
            name=node.replace("-", " ").title(),
            manufacturer=manufacturer,
            model="satellite",
        )
        if area_id:
            dr.async_get(hass).async_update_device(device.id, area_id=area_id)
        echo = FakeEcho(hass, node, mac, device_id=device.id)
        reg = er.async_get(hass)
        if room is not None:
            echo.room_entity = reg.async_get_or_create(
                "text", "esphome", f"{mac}/0/text/Room",
                config_entry=entry, device_id=device.id,
            ).entity_id
            self.by_room_entity[echo.room_entity] = echo
            echo.set_room(room)
        if device_name is not None:
            echo.name_entity = reg.async_get_or_create(
                "text", "esphome", f"{mac}/0/text/Device name",
                config_entry=entry, device_id=device.id,
            ).entity_id
            self.by_name_entity[echo.name_entity] = echo
            hass.states.async_set(echo.name_entity, device_name)
        if room_eq:
            echo.switch_entity = reg.async_get_or_create(
                "switch", "esphome", f"{mac}/0/switch/Room EQ",
                config_entry=entry, device_id=device.id,
            ).entity_id
            echo.filters_entity = reg.async_get_or_create(
                "sensor", "esphome", f"{mac}/0/text_sensor/Room EQ filters",
                config_entry=entry, device_id=device.id,
            ).entity_id
            echo.set_eq(True, FILTERS)
            prefix = node.replace("-", "_")

            @callback
            def set_room_eq(call: ServiceCall) -> None:
                echo.eq_calls.append(dict(call.data))
                echo.set_eq(bool(call.data["enabled"]), call.data["filters"])

            @callback
            def sweep(call: ServiceCall) -> None:
                echo.sweep_calls.append(call.data["repeats"])

            hass.services.async_register("esphome", f"{prefix}_set_room_eq", set_room_eq)
            hass.services.async_register("esphome", f"{prefix}_room_eq_sweep", sweep)
            if ident:

                @callback
                def room_ident(call: ServiceCall) -> None:
                    echo.ident_calls.append(dict(call.data))

                hass.services.async_register(
                    "esphome", f"{prefix}_room_ident", room_ident
                )
        await hass.async_block_till_done()
        return echo


@pytest.fixture
async def echoes(hass: HomeAssistant) -> EchoFactory:
    """Factory for fake Echos; ESPHome itself is marked loaded, not run."""
    hass.config.components.add("esphome")
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, "websocket_api", {})
    hass.config.components.update({"frontend", "panel_custom", "repairs"})
    return EchoFactory(hass)


@pytest.fixture
async def setup_integration(hass: HomeAssistant):
    """Add and set up the LibreEcho entry."""

    async def _setup() -> MockConfigEntry:
        entry = MockConfigEntry(domain=DOMAIN, title="LibreEcho")
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return _setup
