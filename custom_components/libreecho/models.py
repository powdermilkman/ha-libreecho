"""Model roles: which model does which kind of work.

- **voice**: every spoken request. This is the agent the Speaker-aware
  assistant wraps (the integration's "Conversation agent" option).
- **research**: questions that take several steps or the browser. Answers
  usually arrive later, as a notification.
- **background**: work nobody is waiting for, such as picking out memories.
  Best a cheap or local model.

Each role is any Home Assistant conversation agent or AI Task entity. A role
that isn't set falls back: background to research to voice. Plugins ask for a
role, never for a model, so changing a model is one setting.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import CONF_AGENT, CONF_BACKGROUND_MODEL, CONF_RESEARCH_MODEL, DOMAIN

_LOGGER = logging.getLogger(__name__)

VOICE: Final = "voice"
RESEARCH: Final = "research"
BACKGROUND: Final = "background"
ROLES: Final = (VOICE, RESEARCH, BACKGROUND)
_OPTION = {VOICE: CONF_AGENT, RESEARCH: CONF_RESEARCH_MODEL, BACKGROUND: CONF_BACKGROUND_MODEL}
_FALLBACK = {VOICE: (), RESEARCH: (VOICE,), BACKGROUND: (RESEARCH, VOICE)}


def _entry(hass: HomeAssistant) -> ConfigEntry | None:
    entries = hass.config_entries.async_entries(DOMAIN)
    return entries[0] if entries else None


def model_for(hass: HomeAssistant, role: str) -> str | None:
    """The conversation agent id or AI Task entity id for a role, after fallbacks."""
    if role not in ROLES:
        raise ValueError(f"Unknown model role {role}")
    entry = _entry(hass)
    options = entry.options if entry else {}
    for candidate in (role, *_FALLBACK[role]):
        if value := options.get(_OPTION[candidate]):
            return value
    return None


def roles(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """Each role, what it is set to, and what it actually uses."""
    entry = _entry(hass)
    options = entry.options if entry else {}
    return {
        role: {"set": options.get(_OPTION[role]), "uses": model_for(hass, role)}
        for role in ROLES
    }


async def async_ask(
    hass: HomeAssistant,
    role: str,
    prompt: str,
    *,
    instructions: str | None = None,
    structure: dict[str, Any] | None = None,
    task_name: str = "LibreEcho",
) -> Any:
    """Ask the role's model. Returns text, or a dict when a structure is given.

    A structure (Home Assistant's selector-style AI Task structure) needs an
    AI Task entity; a conversation agent is asked for plain text.
    """
    model = model_for(hass, role)
    if model is None:
        raise HomeAssistantError(f"No model is set for {role} work")
    text = f"{instructions}\n\n{prompt}" if instructions else prompt
    if model.startswith("ai_task."):
        data: dict[str, Any] = {"task_name": task_name, "entity_id": model, "instructions": text}
        if structure:
            data["structure"] = structure
        response = await hass.services.async_call(
            "ai_task", "generate_data", data, blocking=True, return_response=True
        )
        return (response or {}).get("data")
    if structure:
        raise HomeAssistantError(
            f"The {role} model is a conversation agent; structured answers need an AI Task entity"
        )
    result = await conversation.async_converse(hass, text, None, Context(), agent_id=model)
    return result.response.speech.get("plain", {}).get("speech", "")
