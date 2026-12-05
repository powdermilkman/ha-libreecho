"""Intents of the People layer: "it's Enrie".

When voice ID can't tell who is speaking, the assistant may ask, and the
answer is passed back here. It holds for the rest of the conversation as
"probably" them (never "known"), and the clip is suggested as them on the
Voices page, where one tap confirms it and voice ID learns their voice.
"""

from __future__ import annotations

import voluptuous as vol

from homeassistant.helpers import config_validation as cv, intent

from .const import DOMAIN

INTENT_I_AM = "LibreEchoIAm"


class IAmIntent(intent.IntentHandler):
    """The person speaking says who they are."""

    intent_type = INTENT_I_AM
    description = (
        "Use when the person speaking tells you who they are, for example after "
        "you asked because voice recognition didn't know them ('it's Enrie', "
        "'this is Austin'). name is the name they gave. Do not use it to guess."
    )
    slot_schema = {vol.Required("name"): cv.string}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        hass = intent_obj.hass
        slots = self.async_validate_slots(intent_obj.slots)
        name = slots["name"]["value"].strip()
        response = intent_obj.create_response()
        people = hass.data.get(DOMAIN, {}).get("people")
        if people is None:
            raise intent.IntentHandleError("Voice ID is not available")
        person = people.find(name)
        if person is None:
            response.async_set_speech(
                f"I don't know anyone called {name} yet. Add them in the Voices page "
                "in Home Assistant."
            )
            return response
        if people.async_claim(intent_obj.device_id, person) is None:
            response.async_set_speech(f"Thanks, {person.call_name or person.name}.")
            return response
        response.async_set_speech(
            f"Thanks, {person.call_name or person.name}. I'll remember that for this conversation."
        )
        return response
