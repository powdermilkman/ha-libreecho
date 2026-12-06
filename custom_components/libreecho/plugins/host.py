"""Finds, loads and runs plugins, and keeps their on/off state and settings."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir, llm
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.integration_platform import async_process_integration_platforms
from homeassistant.helpers.storage import Store
from homeassistant.util.json import JsonObjectType

from ..const import DOMAIN
from . import PLUGIN_API_VERSION, ContextLine, LibreEchoPlugin, ToolResult, tool_result
from .api import LibreEchoAPI

if TYPE_CHECKING:
    from homeassistant.components.conversation import ConversationResult

    from ..people import Turn

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.plugins"
STORAGE_VERSION = 1
SAVE_DELAY = 2
SIGNAL_PLUGINS = f"{DOMAIN}_plugins_changed"
ISSUE_PLUGIN_API = "plugin_api"
KEY_RE = re.compile(r"^[a-z0-9_]{1,32}$")
# The whole extra prompt from plugins stays under this, lowest priority trimmed first.
CONTEXT_MAX_CHARS = 1500
CONTEXT_TIMEOUT = 0.5


class PluginHost:
    """Every plugin LibreEcho knows about."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.plugins: dict[str, LibreEchoPlugin] = {}
        self.running: set[str] = set()
        self.errors: dict[str, str] = {}
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, Any] = {"disabled": [], "people": {}}
        self._tasks: set[asyncio.Task] = set()
        self._domains: set[str] = set()

    async def async_load(self) -> None:
        raw = await self._store.async_load() or {}
        self._data = {"disabled": list(raw.get("disabled", [])), "people": dict(raw.get("people", {}))}

    def save(self) -> None:
        self._store.async_delay_save(lambda: self._data, SAVE_DELAY)

    async def async_flush(self) -> None:
        await self._store.async_save(self._data)

    async def async_discover(self) -> None:
        """Load plugins from every integration that has a libreecho.py.

        Later-loaded integrations are picked up too. Home Assistant keeps the
        listener for good, so it looks up the current host each time.
        """
        await async_process_integration_platforms(
            self.hass, DOMAIN, _process_platform, wait_for_platforms=True
        )

    async def async_add_platform(self, domain: str, platform: Any) -> None:
        if domain in self._domains:
            return
        self._domains.add(domain)
        try:
            plugin = await platform.async_get_plugin(self.hass)
        except Exception:
            _LOGGER.exception("The LibreEcho plugin in %s failed to load", domain)
            return
        await self.async_add(plugin)

    # -- adding, turning on and off --------------------------------------

    async def async_add(self, plugin: LibreEchoPlugin) -> None:
        key = plugin.key
        if not KEY_RE.match(key or ""):
            _LOGGER.error("A LibreEcho plugin has an invalid key %r; not loaded", key)
            return
        if key in self.plugins:
            _LOGGER.error("Two LibreEcho plugins use the key %s; the second is not loaded", key)
            return
        self.plugins[key] = plugin
        issue_id = f"{ISSUE_PLUGIN_API}_{key}"
        if plugin.api_version > PLUGIN_API_VERSION:
            self.errors[key] = (
                f"Needs plugin API {plugin.api_version}; this LibreEcho has {PLUGIN_API_VERSION}."
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_PLUGIN_API,
                translation_placeholders={
                    "name": plugin.name or key,
                    "needs": str(plugin.api_version),
                    "has": str(PLUGIN_API_VERSION),
                },
            )
            self._changed()
            return
        ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        if key not in self._data["disabled"]:
            await self._async_start(plugin)
        self._changed()

    async def _async_start(self, plugin: LibreEchoPlugin) -> None:
        try:
            await plugin.async_setup(LibreEchoAPI(self.hass, self, plugin.key))
        except Exception as err:
            _LOGGER.exception("LibreEcho plugin %s failed to start", plugin.key)
            self.errors[plugin.key] = f"Failed to start: {err}"
            return
        self.errors.pop(plugin.key, None)
        self.running.add(plugin.key)

    async def _async_stop(self, plugin: LibreEchoPlugin) -> None:
        if plugin.key not in self.running:
            return
        self.running.discard(plugin.key)
        try:
            await plugin.async_unload()
        except Exception:
            _LOGGER.exception("LibreEcho plugin %s failed to stop", plugin.key)

    async def async_set_enabled(self, key: str, enabled: bool) -> None:
        plugin = self.plugins[key]
        disabled = set(self._data["disabled"])
        if enabled:
            disabled.discard(key)
            self._data["disabled"] = sorted(disabled)
            if key not in self.running and plugin.api_version <= PLUGIN_API_VERSION:
                await self._async_start(plugin)
        else:
            disabled.add(key)
            self._data["disabled"] = sorted(disabled)
            await self._async_stop(plugin)
        self.save()
        self._changed()

    async def async_unload(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for plugin in list(self.plugins.values()):
            await self._async_stop(plugin)

    @callback
    def _changed(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_PLUGINS)

    def active(self) -> list[LibreEchoPlugin]:
        return [self.plugins[k] for k in sorted(self.running)]

    def enabled(self, key: str) -> bool:
        return key not in self._data["disabled"]

    # -- per-person settings ---------------------------------------------

    def settings_of(self, key: str) -> dict[str, dict[str, Any]]:
        return self._data["people"].get(key, {})

    def person_settings(self, key: str, person_id: str) -> dict[str, Any]:
        return self.settings_of(key).get(person_id, {})

    def set_person_setting(self, key: str, person_id: str, field: str, value: Any) -> None:
        per = self._data["people"].setdefault(key, {}).setdefault(person_id, {})
        if value in (None, ""):
            per.pop(field, None)
        else:
            per[field] = value
        self.save()

    def forget_person(self, person_id: str) -> None:
        for per in self._data["people"].values():
            per.pop(person_id, None)
        self.save()

    # -- per request -----------------------------------------------------

    def tools(self, turn: Turn | None) -> list[llm.Tool]:
        """Every running plugin's tools for this request, named <plugin>_<tool>."""
        tools: list[llm.Tool] = []
        for plugin in self.active():
            try:
                for tool in plugin.tools(turn):
                    tools.append(_Named(plugin.key, tool))
            except Exception:
                _LOGGER.exception("LibreEcho plugin %s failed to give its tools", plugin.key)
        return tools

    async def async_context(self, turn: Turn) -> str:
        """The plugins' prompt lines, best first, cut to CONTEXT_MAX_CHARS."""
        plugins = self.active()
        if not plugins:
            return ""

        async def one(plugin: LibreEchoPlugin) -> list[ContextLine]:
            try:
                return await asyncio.wait_for(plugin.async_context(turn), CONTEXT_TIMEOUT)
            except TimeoutError:
                _LOGGER.warning("LibreEcho plugin %s was too slow with its context", plugin.key)
            except Exception:
                _LOGGER.exception("LibreEcho plugin %s failed to give context", plugin.key)
            return []

        lines = [line for found in await asyncio.gather(*(one(p) for p in plugins)) for line in found]
        lines.sort(key=lambda line: line.priority)
        kept: list[str] = []
        used = 0
        for line in lines:
            text = " ".join(line.text.split())
            if not text or used + len(text) + 1 > CONTEXT_MAX_CHARS:
                continue
            kept.append(text)
            used += len(text) + 1
        return "\n".join(kept)

    @callback
    def async_after_turn(self, turn: Turn, result: ConversationResult) -> None:
        for plugin in self.active():
            task = self.hass.async_create_background_task(
                self._after(plugin, turn, result), f"libreecho plugin {plugin.key} after turn"
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _after(self, plugin: LibreEchoPlugin, turn: Turn, result: ConversationResult) -> None:
        try:
            await plugin.async_after_turn(turn, result)
        except Exception:
            _LOGGER.exception("LibreEcho plugin %s failed after a request", plugin.key)

    def tabs(self) -> list[dict[str, str]]:
        tabs = []
        for plugin in self.active():
            try:
                tab = plugin.panel()
            except Exception:
                _LOGGER.exception("LibreEcho plugin %s failed to give its tab", plugin.key)
                continue
            if tab is not None:
                tabs.append({"id": f"{plugin.key}-{tab.id}", "title": tab.title, "page": tab.url})
        return tabs


async def _process_platform(hass: HomeAssistant, domain: str, platform: Any) -> None:
    host: PluginHost | None = hass.data.get(DOMAIN, {}).get("plugins")
    if host is None or domain == DOMAIN or not hasattr(platform, "async_get_plugin"):
        return
    await host.async_add_platform(domain, platform)


class _Named(llm.Tool):
    """A plugin's tool offered as libreecho__<plugin>_<tool>."""

    def __init__(self, key: str, tool: llm.Tool) -> None:
        self._tool = tool
        self.name = f"{DOMAIN}__{key}_{tool.name}"[:64]
        self.description = tool.description
        self.parameters = tool.parameters
        self.integration = DOMAIN
        self.title = getattr(tool, "title", None)

    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> ToolResult | JsonObjectType:
        # Plugin tools that are not PluginTools may still hand back a dict.
        return tool_result(await self._tool.async_call(hass, tool_input, llm_context))
