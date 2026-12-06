"""The LibreEcho plugin API (experimental, version 1).

A plugin is a Home Assistant custom integration that depends on
``libreecho`` and has a ``libreecho.py`` file with::

    from custom_components.libreecho.plugins import LibreEchoPlugin

    async def async_get_plugin(hass):
        return MyPlugin()

LibreEcho finds that file the way Home Assistant finds other integration
platforms, so a plugin installs through HACS like any integration and gets
its own settings through its own config flow. LibreEcho's own built-in
plugins use exactly the same API.

A plugin can add any of these (all optional):

- **tools** for the assistant (``tools``), asked for on every request, so a
  plugin can leave a tool out for guests or unknown speakers;
- **context**, a few lines for the prompt given who is speaking
  (``async_context``), trimmed to a shared budget by priority;
- **per-person settings** (``person_fields``), shown for each person on
  LibreEcho's Plugins tab and read with ``api.person_setting``;
- **after-turn work** (``async_after_turn``), run after the reply so it never
  slows one down;
- **a tab** in the LibreEcho sidebar entry (``panel``).

A plugin acts on voice devices only through ``LibreEchoAPI`` (``api.py``):
speak, play a sound, glow, ask a model by role, and look up people. Do not
disturb, whisper mode and input limits are applied there, for every plugin
alike, and it works the same on Echos and on other Assist satellites.

A tool's ``async_run`` returns a ``ToolResult`` (re-exported here, or use
``tool_result``). A plain dict still works: LibreEcho wraps it, and marks it as
an error when it has an ``"error"`` key, so the model is told the call failed.

Within API version 1 things are only added. A plugin written for a newer
version than the installed LibreEcho is not loaded, and Repairs says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from homeassistant.helpers import llm
from homeassistant.util.json import JsonObjectType

try:
    from homeassistant.helpers.llm import ToolResult
except ImportError:  # Home Assistant before ToolResult: tools return the dict itself
    ToolResult = None  # type: ignore[assignment,misc]

if TYPE_CHECKING:
    from homeassistant.components.conversation import ConversationResult
    from homeassistant.core import HomeAssistant

    from ..people import Turn
    from .api import LibreEchoAPI

PLUGIN_API_VERSION: Final = 1
PLUGIN_API_STATUS: Final = "experimental"


def tool_result(result: Any, *, error: bool | None = None) -> Any:
    """``result`` as a ToolResult, for Home Assistant's tool calls.

    A ToolResult passes through unchanged. A dict becomes one, marked as an
    error when it has an ``"error"`` key unless ``error`` says otherwise. On a
    Home Assistant without ToolResult the dict is given back as it is.
    """
    if ToolResult is None or isinstance(result, ToolResult):
        return result
    if error is None:
        error = isinstance(result, dict) and "error" in result
    return ToolResult(data=result, error=error)


@dataclass
class ContextLine:
    """A line for the prompt. Lower priority numbers are kept first."""

    text: str
    priority: int = 50


@dataclass
class PersonField:
    """A per-person setting a plugin needs, e.g. "Audiobookshelf account".

    kind is "text", "select" (pick from options), "entity" (pick an entity of
    ``domain``) or "boolean". Secrets belong in the plugin's own config entry,
    never here.
    """

    key: str
    label: str
    kind: str = "text"
    options: list[str] = field(default_factory=list)
    domain: str | None = None
    help: str | None = None


@dataclass
class PanelTab:
    """A tab in the LibreEcho sidebar entry: an HTML page shown in a frame.

    The page gets Home Assistant's ``hass`` object as
    ``window.frameElement.hass``, like LibreEcho's own tabs.
    """

    id: str
    title: str
    url: str


class LibreEchoPlugin:
    """Base class for plugins. Override what you need."""

    #: Unique, a-z0-9_ (usually the plugin integration's domain).
    key: str = ""
    name: str = ""
    description: str = ""
    version: str = "0"
    api_version: int = PLUGIN_API_VERSION
    builtin: bool = False

    api: LibreEchoAPI

    async def async_setup(self, api: LibreEchoAPI) -> None:
        """Called when the plugin is turned on. Keep ``api`` to use later."""
        self.api = api

    async def async_unload(self) -> None:
        """Called when the plugin is turned off or LibreEcho unloads."""

    def tools(self, turn: Turn | None) -> list[llm.Tool]:
        """Tools for this request. ``turn`` is None when no device asked."""
        return []

    async def async_context(self, turn: Turn) -> list[ContextLine]:
        """Lines for the prompt. Must be quick: the request waits for it."""
        return []

    def person_fields(self) -> list[PersonField]:
        return []

    async def async_after_turn(self, turn: Turn, result: ConversationResult) -> None:
        """Runs in the background after the reply has been given."""

    def panel(self) -> PanelTab | None:
        return None


class PluginTool(llm.Tool):
    """A tool that is told who is speaking.

    Subclass it, set ``name``, ``description`` and ``parameters`` (a
    voluptuous schema), and implement ``async_run``. LibreEcho prefixes the
    name with the plugin's key when it offers the tool.
    """

    plugin: LibreEchoPlugin

    def __init__(self, plugin: LibreEchoPlugin) -> None:
        self.plugin = plugin

    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> ToolResult | JsonObjectType:
        turn = self.plugin.api.people.current(llm_context.device_id)
        return tool_result(await self.async_run(turn, tool_input.tool_args, llm_context))

    async def async_run(
        self, turn: Turn | None, args: dict[str, Any], llm_context: llm.LLMContext
    ) -> ToolResult | JsonObjectType:
        raise NotImplementedError


__all__ = [
    "PLUGIN_API_STATUS",
    "PLUGIN_API_VERSION",
    "ContextLine",
    "LibreEchoPlugin",
    "PanelTab",
    "PersonField",
    "PluginTool",
    "ToolResult",
    "tool_result",
]
