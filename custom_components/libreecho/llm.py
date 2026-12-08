"""Offer LibreEcho's tools, and its plugins' tools, to LLM conversation agents.

Home Assistant asks each integration's llm platform for its tools; registering
an intent alone no longer puts it in front of an agent.
"""

from __future__ import annotations

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import intent
from homeassistant.helpers.llm import LLM_API_ASSIST, IntentTool, LLMContext, Tool

from .const import DOMAIN

INTENTS = {
    "LibreEchoCall": "Call a room",
    "LibreEchoRemindPerson": "Remind a person",
    "LibreEchoIAm": "Say who is speaking",
    "LibreEchoSleepTimer": "Set a sleep timer",
    "LibreEchoSleepTimerCancel": "Cancel the sleep timer",
    "LibreEchoReadInbox": "Read the notifications",
    "LibreEchoSetAlarm": "Set an alarm",
    "LibreEchoListAlarms": "List the alarms",
    "LibreEchoCancelAlarm": "Cancel or skip an alarm",
    "LibreEchoSnoozeAlarm": "Snooze the alarm",
    "LibreEchoStopAlarm": "Stop the alarm",
}


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """The intents this integration has registered, as tools."""
    if api_id != LLM_API_ASSIST:
        return None
    data = hass.data.get(DOMAIN, {})
    tools: list[Tool] = [
        IntentTool(
            f"{DOMAIN}__{handler.intent_type}",
            handler,
            title=INTENTS[handler.intent_type],
            integration=DOMAIN,
        )
        for handler in intent.async_get(hass)
        if handler.intent_type in INTENTS
    ]
    host = data.get("plugins")
    people = data.get("people")
    if host is not None:
        turn = people.current(llm_context.device_id) if people is not None else None
        tools.extend(host.tools(turn))
    return LLMTools(tools=tools) if tools else None
