"""Config flow: one entry covers every Echo found through ESPHome.

Its options pick the engines voice ID wraps: the speech-to-text engine the
"Voice ID speech-to-text" proxy passes audio to, and the conversation agent
the "Speaker-aware assistant" hands requests to.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er, selector

from .const import CONF_AGENT, CONF_STT_ENTITY, DOMAIN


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

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return LibreEchoOptionsFlow()


class LibreEchoOptionsFlow(OptionsFlow):
    """Choose what voice ID wraps."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        registry = er.async_get(self.hass)
        ours = {
            e.entity_id
            for e in er.async_entries_for_config_entry(registry, self.config_entry.entry_id)
        }
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_STT_ENTITY) in ours or user_input.get(CONF_AGENT) in ours:
                errors["base"] = "not_ours"
            else:
                return self.async_create_entry(
                    data={k: v for k, v in user_input.items() if v}
                )
        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_STT_ENTITY,
                    description={"suggested_value": options.get(CONF_STT_ENTITY)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="stt", exclude_entities=list(ours))
                ),
                vol.Optional(
                    CONF_AGENT,
                    description={"suggested_value": options.get(CONF_AGENT)},
                ): selector.ConversationAgentSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
