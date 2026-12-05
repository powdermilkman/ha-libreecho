"""The Plugins tab: what's installed, on/off, its tools and per-person settings."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .. import models
from ..adapters import async_get_voice_devices
from ..const import DOMAIN
from . import PLUGIN_API_STATUS, PLUGIN_API_VERSION
from .host import PluginHost


def _host(hass: HomeAssistant) -> PluginHost:
    return hass.data[DOMAIN]["plugins"]


@callback
def async_setup_ws(hass: HomeAssistant) -> None:
    for command in (ws_list, ws_enable, ws_person_setting):
        websocket_api.async_register_command(hass, command)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "libreecho/plugins/list"})
@callback
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    host = _host(hass)
    people = hass.data[DOMAIN]["people"]
    plugins: list[dict[str, Any]] = []
    for key, plugin in sorted(host.plugins.items()):
        try:
            tools = [t.name for t in plugin.tools(None)] if key in host.running else []
        except Exception:  # noqa: BLE001
            tools = []
        plugins.append(
            {
                "key": key,
                "name": plugin.name or key,
                "description": plugin.description,
                "version": plugin.version,
                "api_version": plugin.api_version,
                "builtin": plugin.builtin,
                "enabled": host.enabled(key),
                "running": key in host.running,
                "error": host.errors.get(key),
                "tools": tools,
                "fields": [asdict(f) for f in plugin.person_fields()],
                "settings": host.settings_of(key),
            }
        )
    connection.send_result(
        msg["id"],
        {
            "api": {"version": PLUGIN_API_VERSION, "status": PLUGIN_API_STATUS},
            "plugins": plugins,
            "people": [
                {"id": p.id, "name": p.name}
                for p in sorted(people.household(), key=lambda p: p.name.casefold())
            ],
            "models": models.roles(hass),
            "devices": [d.as_json() for d in async_get_voice_devices(hass)],
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/plugins/enable",
        vol.Required("key"): str,
        vol.Required("enabled"): bool,
    }
)
@websocket_api.async_response
async def ws_enable(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    host = _host(hass)
    if msg["key"] not in host.plugins:
        connection.send_error(msg["id"], "not_found", "That plugin was not found")
        return
    await host.async_set_enabled(msg["key"], msg["enabled"])
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/plugins/person_setting",
        vol.Required("key"): str,
        vol.Required("person_id"): str,
        vol.Required("field"): str,
        vol.Required("value"): vol.Any(None, str, bool, int, float),
    }
)
@callback
def ws_person_setting(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    host = _host(hass)
    plugin = host.plugins.get(msg["key"])
    if plugin is None or msg["person_id"] not in hass.data[DOMAIN]["people"].people:
        connection.send_error(msg["id"], "not_found", "That plugin or person was not found")
        return
    field = next((f for f in plugin.person_fields() if f.key == msg["field"]), None)
    if field is None:
        connection.send_error(msg["id"], "not_found", "That setting was not found")
        return
    value = msg["value"]
    if field.kind == "select" and value not in (None, "", *field.options):
        connection.send_error(msg["id"], "invalid", "Pick one of the options")
        return
    if isinstance(value, str) and len(value) > 500:
        connection.send_error(msg["id"], "invalid", "That is too long")
        return
    host.set_person_setting(msg["key"], msg["person_id"], msg["field"], value)
    connection.send_result(msg["id"])
