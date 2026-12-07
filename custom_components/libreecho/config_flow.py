"""Config flow: one entry covers every Echo found through ESPHome.

Its options (the engines voice ID wraps, models, calendars, the Browser
add-on and the wake word trainer) and the people whose music follows them are
set on the Settings tab of the LibreEcho sidebar entry (options.py). The
music follow sub-entry flow stays so Home Assistant can still show and edit
the sub-entries on the integration's card.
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
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .const import (
    CONF_BROWSER_TOKEN,
    CONF_BROWSER_URL,
    CONF_LOCATION_ENTITY,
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
