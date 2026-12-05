"""Reminders by person, and the household inbox they live in.

"Remind Sam to take the bins out" is kept here until an Echo next recognises
Sam's voice. Then the Speaker-aware assistant adds it to the end of the answer
to whatever Sam asked: "...it's 18 degrees. Also, Austin asked me to remind you
to take the bins out." A reminder is only ever spoken to the person it is for,
never on a guest's or an unrecognised turn, and it waits as long as it takes.

The same store is the inbox (inbox.py): each item is a *reminder* (said after
the next answer to its person, or for a general reminder to whoever of the
household speaks next) or a *notification* (the ring glows; an Action press or
"read my notifications" reads it). Items come from voice, calendars and
automations (``libreecho.notify``).

Reminders are left through the ``LibreEchoRemindPerson`` intent. Home
Assistant offers registered intents to LLM conversation agents as tools, so an
agent with the Assist API can call it directly. The Voices page lists and
deletes them.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncGenerator
from dataclasses import asdict, dataclass, field
from typing import Any

import voluptuous as vol
from homeassistant.components.conversation import ConversationResult
from homeassistant.components.conversation.chat_log import current_chat_log
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import intent
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .speaker.store import Person

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.reminders"
STORAGE_VERSION = 1
SAVE_DELAY = 1
INTENT_REMIND = "LibreEchoRemindPerson"
EVENT_DELIVERED = f"{DOMAIN}_reminder_delivered"
MESSAGE_MAX = 300
# Who left a reminder is taken from voice ID's answer on that Echo, if it is this recent.
FROM_SECONDS = 120
# Words a reminder can start with and still follow "remind you" ("to ...", "that ...").
JOINERS = ("to ", "that ", "about ", "of ", "not to ", "when ", "if ")


REMINDER = "reminder"
NOTIFICATION = "notification"
KINDS = (REMINDER, NOTIFICATION)


@dataclass
class Reminder:
    """One inbox item: a reminder for a person (or anyone), or a notification."""

    id: str
    person_id: str | None
    text: str
    from_name: str | None = None
    created: str = field(default_factory=lambda: dt_util.utcnow().isoformat())
    kind: str = REMINDER
    source: str = "voice"
    title: str | None = None
    # Where a notification glows; empty means every voice device.
    device_ids: list[str] = field(default_factory=list)
    # A person's reminder nobody passed on in time also glows, like a notification.
    escalated: bool = False
    # Calendar event key, so an event becomes one item however often it is seen.
    key: str | None = None

    @property
    def glows(self) -> bool:
        return self.kind == NOTIFICATION or self.escalated


class ReminderStore:
    """Pending reminders, saved in .storage/libreecho.reminders."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.items: dict[str, Reminder] = {}
        # Called after any add or remove (the inbox's glow).
        self.listeners: list = []

    async def async_load(self) -> None:
        raw = await self._store.async_load() or {}
        known = set(Reminder.__dataclass_fields__)
        self.items = {
            r["id"]: Reminder(**{k: v for k, v in r.items() if k in known})
            for r in raw.get("reminders", [])
        }

    def _raw(self) -> dict[str, Any]:
        return {"reminders": [asdict(r) for r in self.items.values()]}

    def save(self) -> None:
        self._store.async_delay_save(self._raw, SAVE_DELAY)

    async def async_flush(self) -> None:
        await self._store.async_save(self._raw())

    def add(
        self,
        person_id: str | None,
        text: str,
        from_name: str | None = None,
        *,
        kind: str = REMINDER,
        source: str = "voice",
        title: str | None = None,
        device_ids: list[str] | None = None,
        key: str | None = None,
    ) -> Reminder:
        if key is not None and (old := self.by_key(key)) is not None:
            return old
        reminder = Reminder(
            uuid.uuid4().hex, person_id, clean_text(text), from_name,
            kind=kind, source=source, title=title, device_ids=list(device_ids or []), key=key,
        )
        self.items[reminder.id] = reminder
        self.save()
        for listener in list(self.listeners):
            listener()
        return reminder

    def by_key(self, key: str) -> Reminder | None:
        return next((r for r in self.items.values() if r.key == key), None)

    def pending_for(self, person_id: str) -> list[Reminder]:
        """This person's own reminders, oldest first."""
        return sorted(
            (r for r in self.items.values() if r.person_id == person_id and r.kind == REMINDER),
            key=lambda r: r.created,
        )

    def general(self) -> list[Reminder]:
        """Reminders for whoever of the household speaks next."""
        return sorted(
            (r for r in self.items.values() if r.person_id is None and r.kind == REMINDER),
            key=lambda r: r.created,
        )

    def glowing_for(self, device_id: str) -> list[Reminder]:
        """Notifications (and escalated reminders) that glow on this device, oldest first."""
        return sorted(
            (
                r for r in self.items.values()
                if r.glows and (not r.device_ids or device_id in r.device_ids)
            ),
            key=lambda r: r.created,
        )

    def remove(self, ids: list[str]) -> None:
        for reminder_id in ids:
            self.items.pop(reminder_id, None)
        self.save()
        for listener in list(self.listeners):
            listener()

    def forget_person(self, person_id: str) -> None:
        self.remove([r.id for r in self.items.values() if r.person_id == person_id])


def clean_text(text: str) -> str:
    """One line, no trailing full stop, at most MESSAGE_MAX characters."""
    text = " ".join(text.split()).strip().rstrip(".!")
    return text[:MESSAGE_MAX]


def _clause(text: str) -> str:
    """The reminder phrased to follow "remind you"."""
    low = text.casefold()
    if low.startswith(JOINERS):
        return " " + text
    return ": " + text


def reminder_speech(reminders: list[Reminder]) -> str:
    """What is added after the answer, e.g. "Also, Austin asked me to remind you to call Mum."."""
    parts = []
    for reminder in reminders:
        if reminder.from_name is None and reminder.source != "voice":
            # A calendar event or an automation: say it as it is.
            parts.append(f"a reminder: {reminder.text}.")
            continue
        who = reminder.from_name or "someone"
        parts.append(f"{who} asked me to remind you{_clause(reminder.text)}.")
    if len(parts) == 1:
        return "Also, " + parts[0]
    return "Also, " + " And ".join(parts)


def find_person(people: dict[str, Person], name: str) -> Person | None:
    """A non-guest person by name: exact first, then by first name."""
    wanted = " ".join(name.casefold().split())
    candidates = [p for p in people.values() if not p.guest]
    for person in candidates:
        if person.name.casefold() == wanted:
            return person
    first = [p for p in candidates if p.name.casefold().split()[:1] == wanted.split()[:1]]
    return first[0] if len(first) == 1 else None


class RemindPersonIntent(intent.IntentHandler):
    """Leave a reminder for someone in the household."""

    intent_type = INTENT_REMIND
    description = (
        "Leave a spoken reminder or message for someone who lives here. It is said "
        "to them, after the answer to their next request, the next time a LibreEcho "
        "recognises their voice. Use it for requests like 'remind Sam to take the "
        "bins out' or 'tell Sam that dinner is at seven'. person is their name; "
        "message is what to say, phrased to follow 'remind you', for example "
        "'to take the bins out' or 'that dinner is at seven'."
    )
    slot_schema = {
        vol.Required("person"): cv.string,
        vol.Required("message"): cv.string,
    }

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        hass = intent_obj.hass
        slots = self.async_validate_slots(intent_obj.slots)
        name = slots["person"]["value"].strip()
        message = clean_text(slots["message"]["value"])
        response = intent_obj.create_response()
        data = hass.data.get(DOMAIN, {})
        speaker = data.get("speaker")
        reminders: ReminderStore | None = data.get("reminders")
        if speaker is None or reminders is None or not message:
            raise intent.IntentHandleError("Reminders are not available")
        if not speaker.enabled:
            response.async_set_speech(
                "I can only pass on reminders when voice ID is on. "
                "Turn it on in the Voices page in Home Assistant."
            )
            return response
        person = find_person(speaker.store.data.people, name)
        if person is None:
            response.async_set_speech(
                f"I don't know {name}'s voice yet, so I can't give them a reminder. "
                "Name their voice in the Voices page first."
            )
            return response
        reminders.add(person.id, message, _from_name(hass, speaker, intent_obj.device_id))
        response.async_set_speech(
            f"Okay, I'll remind {person.name} the next time they talk to me."
        )
        return response


def _from_name(hass: HomeAssistant, speaker: Any, device_id: str | None) -> str | None:
    """Who is leaving the reminder, if voice ID just recognised them on this Echo."""
    if device_id is None:
        return None
    people = hass.data.get(DOMAIN, {}).get("people")
    if people is not None:
        turn = people.current(device_id)
        return turn.person.name if turn is not None and turn.household else None
    result = speaker.turn.get(device_id)
    if result is None or result.person is None or result.person.guest:
        return None
    if time.monotonic() - result.at > FROM_SECONDS:
        return None
    return result.person.name


async def async_deliver(
    hass: HomeAssistant,
    agent_id: str,
    person: Person | None,
    device_id: str | None,
    result: ConversationResult,
    *,
    personal: bool = True,
) -> None:
    """Add this person's reminders, and general ones, to the end of the reply, then forget them.

    ``personal`` is whether the person's own reminders may be given (voice ID
    is sure); general reminders go to anyone of the household.

    The reply speech is extended for a pipeline that speaks the final text. A
    pipeline whose TTS already started streaming the agent's text gets the
    reminder as one more assistant message in the chat log, which reaches the
    stream through the log's delta listener. Exactly one of the two is spoken.
    """
    reminders: ReminderStore | None = hass.data.get(DOMAIN, {}).get("reminders")
    if reminders is None or person is None or person.guest:
        return
    if result.response.response_type == intent.IntentResponseType.ERROR:
        return
    pending = (reminders.pending_for(person.id) if personal else []) + reminders.general()
    if not pending:
        return
    text = reminder_speech(pending)
    speech = result.response.speech.get("plain", {}).get("speech", "")
    result.response.async_set_speech(f"{speech} {text}".strip())
    chat_log = current_chat_log.get()
    if chat_log is not None:

        async def delta() -> AsyncGenerator[dict[str, Any]]:
            yield {"role": "assistant", "content": " " + text}

        async for _ in chat_log.async_add_delta_content_stream(agent_id, delta()):
            pass
    reminders.remove([r.id for r in pending])
    for reminder in pending:
        hass.bus.async_fire(
            EVENT_DELIVERED,
            {
                "person": person.name,
                "person_entity_id": person.person_entity_id,
                "message": reminder.text,
                "from": reminder.from_name,
                "device_id": device_id,
            },
        )
    _LOGGER.debug("Delivered %d reminder(s) to %s", len(pending), person.name)
