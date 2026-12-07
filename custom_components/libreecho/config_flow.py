"""Config flow: one entry covers every Echo found through ESPHome.

Its options pick the engines voice ID wraps: the speech-to-text engine the
"Voice ID speech-to-text" proxy passes audio to, and the conversation agent
the "Speaker-aware assistant" hands requests to. Sub-entries add people whose
music follows them from room to room.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er, selector
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .const import (
    CONF_ADMIN_AGENT,
    CONF_AGENT,
    CONF_BACKGROUND_MODEL,
    CONF_BROWSER_TOKEN,
    CONF_BROWSER_URL,
    CONF_HOUSEHOLD_CALENDARS,
    CONF_LOCATION_ENTITY,
    CONF_RESEARCH_MODEL,
    CONF_VISION_MODEL,
    CONF_WAKE_TRAINER_URL,
    CONF_WAKE_TRAINER_WORD,
    CONF_STT_ENTITY,
    CONF_TTS_ENTITY,
    DOMAIN,
    SUBENTRY_MUSIC_FOLLOW,
)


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

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        """The LibreEcho Browser add-on, found before LibreEcho is set up.

        Once LibreEcho is set up, Home Assistant starts no more discovery
        flows for it; the Browser plugin then asks the Supervisor itself.
        """
        from .builtin.browser import discovery_url

        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        url, token = discovery_url(discovery_info.config)
        if not url:
            return self.async_abort(reason="browser_incomplete")
        self._browser = {CONF_BROWSER_URL: url, CONF_BROWSER_TOKEN: token}
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="LibreEcho", data=self._browser)
        return self.async_show_form(step_id="hassio_confirm")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return LibreEchoOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_MUSIC_FOLLOW: MusicFollowFlow}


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
            if any(
                user_input.get(k) in ours
                for k in (CONF_STT_ENTITY, CONF_TTS_ENTITY, CONF_AGENT, CONF_ADMIN_AGENT, CONF_RESEARCH_MODEL, CONF_BACKGROUND_MODEL,
                          CONF_VISION_MODEL)
            ):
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
                    CONF_TTS_ENTITY,
                    description={"suggested_value": options.get(CONF_TTS_ENTITY)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="tts", exclude_entities=list(ours))
                ),
                vol.Optional(
                    CONF_AGENT,
                    description={"suggested_value": options.get(CONF_AGENT)},
                ): selector.ConversationAgentSelector(),
                vol.Optional(
                    CONF_ADMIN_AGENT,
                    description={"suggested_value": options.get(CONF_ADMIN_AGENT)},
                ): selector.ConversationAgentSelector(),
                vol.Optional(
                    CONF_RESEARCH_MODEL,
                    description={"suggested_value": options.get(CONF_RESEARCH_MODEL)},
                ): selector.ConversationAgentSelector(),
                vol.Optional(
                    CONF_BACKGROUND_MODEL,
                    description={"suggested_value": options.get(CONF_BACKGROUND_MODEL)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        domain=["ai_task", "conversation"], exclude_entities=list(ours)
                    )
                ),
                vol.Optional(
                    CONF_VISION_MODEL,
                    description={"suggested_value": options.get(CONF_VISION_MODEL)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="ai_task", exclude_entities=list(ours))
                ),
                vol.Optional(
                    CONF_HOUSEHOLD_CALENDARS,
                    description={"suggested_value": options.get(CONF_HOUSEHOLD_CALENDARS)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="calendar", multiple=True)
                ),
                vol.Optional(
                    CONF_BROWSER_URL,
                    description={"suggested_value": options.get(CONF_BROWSER_URL)},
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
                ),
                vol.Optional(
                    CONF_BROWSER_TOKEN,
                    description={"suggested_value": options.get(CONF_BROWSER_TOKEN)},
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_WAKE_TRAINER_URL,
                    description={"suggested_value": options.get(CONF_WAKE_TRAINER_URL)},
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
                ),
                vol.Optional(
                    CONF_WAKE_TRAINER_WORD,
                    description={"suggested_value": options.get(CONF_WAKE_TRAINER_WORD)},
                ): selector.TextSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)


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
