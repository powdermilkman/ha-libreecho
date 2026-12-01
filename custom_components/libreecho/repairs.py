"""Repair flows: ask which room an Echo is in, or create the room it named."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import data_entry_flow
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.helpers.selector import AreaSelector, TextSelector

from .const import ISSUE_CHOOSE_ROOM, ISSUE_UNKNOWN_ROOM

CONF_AREA = "area"
CONF_NEW_AREA = "new_area"


class ChooseRoomFlow(RepairsFlow):
    """Pick an existing area for the Echo or name a new one."""

    def __init__(self, device_id: str, room: str | None) -> None:
        """Remember the Echo and, for an unknown room, the name it gave."""
        self._device_id = device_id
        self._room = room

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Start: an unknown room goes to the create step first."""
        if self._room:
            return await self.async_step_create()
        return await self.async_step_choose()

    async def async_step_create(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """The Echo named a room that is not an area: offer to create it."""
        return self.async_show_menu(
            step_id="create",
            menu_options=["create_area", "choose"],
            description_placeholders=self._placeholders(),
        )

    async def async_step_create_area(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Create the area the Echo named and move the Echo into it."""
        assert self._room
        area = ar.async_get(self.hass).async_get_or_create(self._room)
        return self._assign(area.id)

    async def async_step_choose(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Pick an area, or type a new one."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if new := (user_input.get(CONF_NEW_AREA) or "").strip():
                area = ar.async_get(self.hass).async_get_or_create(new)
                return self._assign(area.id)
            if area_id := user_input.get(CONF_AREA):
                return self._assign(area_id)
            errors["base"] = "no_area"
        return self.async_show_form(
            step_id="choose",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_AREA): AreaSelector(),
                    vol.Optional(CONF_NEW_AREA): TextSelector(),
                }
            ),
            errors=errors,
            description_placeholders=self._placeholders(),
        )

    def _assign(self, area_id: str) -> data_entry_flow.FlowResult:
        # The room sync sees the area change, sends the name to the Echo and
        # clears this issue.
        dr.async_get(self.hass).async_update_device(self._device_id, area_id=area_id)
        return self.async_create_entry(data={})

    def _placeholders(self) -> dict[str, str]:
        device = dr.async_get(self.hass).async_get(self._device_id)
        name = (device and (device.name_by_user or device.name)) or "Echo"
        return {"name": name, "room": self._room or ""}


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the flow for one of this integration's fixable issues."""
    assert data is not None
    device_id = str(data["device_id"])
    if issue_id.startswith(ISSUE_UNKNOWN_ROOM):
        return ChooseRoomFlow(device_id, str(data.get("room") or ""))
    if issue_id.startswith(ISSUE_CHOOSE_ROOM):
        return ChooseRoomFlow(device_id, None)
    raise ValueError(f"Unknown issue {issue_id}")
