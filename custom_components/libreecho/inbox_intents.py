"""'Read my notifications': the inbox on any voice device, Action button or not."""

from __future__ import annotations

from homeassistant.helpers import intent

from .const import DOMAIN

INTENT_READ_INBOX = "LibreEchoReadInbox"


class ReadInboxIntent(intent.IntentHandler):
    """Read the notifications waiting for this device, and clear them."""

    intent_type = INTENT_READ_INBOX
    description = (
        "Read the household notifications waiting on this device (the ring glows "
        "amber when there are some): 'read my notifications', 'what's in my inbox', "
        "'why is the light on'. Reading them clears them. Say the returned speech as it is."
    )

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        inbox = intent_obj.hass.data.get(DOMAIN, {}).get("inbox")
        if inbox is None:
            raise intent.IntentHandleError("The inbox is not available")
        text = await inbox.async_read(intent_obj.device_id, speak=False)
        response = intent_obj.create_response()
        response.async_set_speech(text)
        return response
