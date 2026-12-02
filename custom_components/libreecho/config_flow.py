"""Config flow: one entry covers every Echo found through ESPHome.

Sub-entries add people whose music follows them from room to room.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import CONF_LOCATION_ENTITY, DOMAIN, SUBENTRY_MUSIC_FOLLOW


class LibreEchoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the LibreEcho companion integration."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm, then create the single entry."""
        if user_input is not None:
            return self.async_create_entry(title="LibreEcho", data={})
        return self.async_show_form(step_id="user")

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_MUSIC_FOLLOW: MusicFollowFlow}


def _schema(name: str | None = None, entity: str | None = None) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required("name", description={"suggested_value": name}): selector.TextSelector(),
            vol.Required(
                CONF_LOCATION_ENTITY, description={"suggested_value": entity}
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["sensor", "device_tracker"])
            ),
        }
    )


class MusicFollowFlow(ConfigSubentryFlow):
    """Add or change a person whose music follows them."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if user_input is not None:
            name = user_input["name"].strip()
            return self.async_create_entry(
                title=name,
                data={CONF_LOCATION_ENTITY: user_input[CONF_LOCATION_ENTITY]},
            )
        return self.async_show_form(step_id="user", data_schema=_schema())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        sub = self._get_reconfigure_subentry()
        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                sub,
                title=user_input["name"].strip(),
                data={CONF_LOCATION_ENTITY: user_input[CONF_LOCATION_ENTITY]},
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_schema(sub.title, sub.data[CONF_LOCATION_ENTITY]),
        )
