"""Intents for the sleep timer: "stop playing in 30 minutes", "cancel the sleep timer".

The timer goes on the device that heard the request. Offered to LLM agents
as tools (llm.py); Home Assistant's own sentence matching does not know them.
"""

from __future__ import annotations

import voluptuous as vol

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent

from .adapters import async_get_adapter
from .const import DOMAIN
from .sleep_timer import MINUTES_MAX, SleepTimers

INTENT_SLEEP = "LibreEchoSleepTimer"
INTENT_SLEEP_CANCEL = "LibreEchoSleepTimerCancel"


def _setup(intent_obj: intent.Intent):
    hass = intent_obj.hass
    timers: SleepTimers | None = hass.data.get(DOMAIN, {}).get("sleep")
    adapter = async_get_adapter(hass, intent_obj.device_id)
    if timers is None or adapter is None:
        raise intent.IntentHandleError("A sleep timer needs a voice device to set it on")
    return timers, adapter


class SleepTimerIntent(intent.IntentHandler):
    """Stop whatever plays here after some minutes, fading out first."""

    intent_type = INTENT_SLEEP
    description = (
        "Set a sleep timer: after the given minutes, fade out and pause the music, "
        "audiobook or radio playing near the person ('stop in 30 minutes', 'sleep "
        "timer for an hour'). Setting it again changes it. minutes is a whole number "
        f"from 1 to {MINUTES_MAX}. Not for kitchen timers or alarms."
    )
    slot_schema = {vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(1, MINUTES_MAX))}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        minutes = slots["minutes"]["value"]
        timers, adapter = _setup(intent_obj)
        response = intent_obj.create_response()
        try:
            await timers.async_start(adapter, minutes)
        except HomeAssistantError as err:
            raise intent.IntentHandleError(str(err)) from err
        hours, rest = divmod(minutes, 60)
        if hours and rest:
            when = f"{hours} hour{'s' if hours > 1 else ''} and {rest} minute{'s' if rest > 1 else ''}"
        elif hours:
            when = f"{hours} hour{'s' if hours > 1 else ''}"
        else:
            when = f"{minutes} minute{'s' if minutes > 1 else ''}"
        response.async_set_speech(f"OK, I'll fade out and stop in {when}.")
        return response


class SleepTimerCancelIntent(intent.IntentHandler):
    """Cancel the sleep timer here, or say how long it has left."""

    intent_type = INTENT_SLEEP_CANCEL
    description = (
        "Cancel the sleep timer on this device ('cancel the sleep timer', 'keep "
        "playing'). Use the minutes left this returns if they only asked how long "
        "is left and did not ask to cancel: then set it again with the sleep timer tool."
    )

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        timers, adapter = _setup(intent_obj)
        response = intent_obj.create_response()
        left = timers.minutes_left(adapter)
        try:
            running = await timers.async_cancel(adapter)
        except HomeAssistantError as err:
            raise intent.IntentHandleError(str(err)) from err
        response.async_set_speech(
            f"Sleep timer cancelled. It had {left} minute{'s' if left != 1 else ''} left."
            if running
            else "There was no sleep timer."
        )
        return response
