"""People: who said each request, how sure we are, and where people were heard.

Voice ID (speaker/) answers "whose voice is closest?". This layer turns that
into one answer per request, a ``Turn``, that every feature reads instead of
asking voice ID itself:

- **known**: a clear match. Personal things (reminders, their audiobook) are
  fine.
- **probably**: close to someone but under the bar, or someone said who they
  are ("it's Enrie"). The name is used, but items waiting for that person are
  held back until voice ID is sure.
- **unknown**: nobody matched, or the clip was too short. General things only.
- **guest**: a guest's voice. General things only, never personal items.

Follow-ups: a reply too short to judge ("yes") keeps the speaker of the
conversation's previous turn for up to FOLLOW_UP_SECONDS, and so does an
unsure answer about the same person. A clear match for someone else switches.

Every turn is written to the History tab (who, how sure, which Echo, what was
said and answered), kept HISTORY_DAYS. Where each household member was last
heard is kept too, for "nearest Echo" features and the Last heard sensors.
Nothing here is a privacy wall: the household can see everything.

Works with any Assist satellite, not only Echos: a turn needs only a device id.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import timedelta
import logging
import time
from typing import Any, Final

from homeassistant.components.conversation import ConversationInput, ConversationResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .speaker.manager import CURRENT, PROOF_WARNING, SpeakerID, SpeakerResult
from .speaker.store import Person

_LOGGER = logging.getLogger(__name__)

KNOWN: Final = "known"
PROBABLY: Final = "probably"
UNKNOWN: Final = "unknown"
GUEST: Final = "guest"
CONFIDENCES: Final = (KNOWN, PROBABLY, UNKNOWN, GUEST)

REPLY_STYLES: Final = ("short", "normal", "chatty")
STORAGE_KEY = f"{DOMAIN}.people"
STORAGE_VERSION = 1
SAVE_DELAY = 5
# How far under the matching threshold the closest voice may be and still
# count as "probably" them.
PROBABLY_BAND = 0.1
FOLLOW_UP_SECONDS = 300
HISTORY_DAYS = 30
HISTORY_MAX = 5000
TEXT_MAX = 500
# A turn is "current" on its device for this long (tools ask who is speaking).
TURN_SECONDS = 120
SIGNAL_PEOPLE = f"{DOMAIN}_people_changed"
SIGNAL_LAST_HEARD = f"{DOMAIN}_last_heard_{{}}"
ISSUE_LINK_PERSON = "link_person"


@dataclass
class Turn:
    """One request: where it was heard, who said it and how sure we are."""

    device_id: str | None
    text: str
    confidence: str = UNKNOWN
    person: Person | None = None
    score: float | None = None
    follow_up: bool = False
    claimed: bool = False
    conversation_id: str | None = None
    area_id: str | None = None
    device_name: str | None = None
    clip_id: str | None = None
    heard: bool = False
    at: float = field(default_factory=time.monotonic)
    when: str = field(default_factory=lambda: dt_util.utcnow().isoformat())

    @property
    def personal(self) -> bool:
        """True when items meant only for this person may be given to them."""
        return (
            self.confidence == KNOWN
            and self.person is not None
            and not self.person.guest
        )

    @property
    def household(self) -> bool:
        """True when a household member (sure or probably) is speaking."""
        return (
            self.confidence in (KNOWN, PROBABLY)
            and self.person is not None
            and not self.person.guest
        )


@dataclass
class _Conversation:
    person_id: str | None
    confidence: str
    claimed: bool
    at: float


class People:
    """The People layer for the whole installation."""

    def __init__(self, hass: HomeAssistant, speaker: SpeakerID) -> None:
        self.hass = hass
        self.speaker = speaker
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.history: list[dict[str, Any]] = []
        self.last_heard: dict[str, dict[str, Any]] = {}
        self._turns: dict[str, Turn] = {}
        self._conversations: dict[str, _Conversation] = {}

    # -- storage ---------------------------------------------------------

    async def async_load(self) -> None:
        raw = await self._store.async_load() or {}
        self.history = list(raw.get("history", []))
        self.last_heard = dict(raw.get("last_heard", {}))
        self.prune()

    def _raw(self) -> dict[str, Any]:
        return {"history": self.history, "last_heard": self.last_heard}

    def save(self) -> None:
        self._store.async_delay_save(self._raw, SAVE_DELAY)

    async def async_flush(self) -> None:
        await self._store.async_save(self._raw())

    def prune(self) -> None:
        cutoff = (dt_util.utcnow() - timedelta(days=HISTORY_DAYS)).isoformat()
        self.history = [h for h in self.history if h["when"] >= cutoff][-HISTORY_MAX:]

    # -- people ----------------------------------------------------------

    @property
    def people(self) -> dict[str, Person]:
        return self.speaker.store.data.people

    def person(self, person_id: str | None) -> Person | None:
        return self.people.get(person_id or "")

    def household(self) -> list[Person]:
        return [p for p in self.people.values() if not p.guest]

    def find(self, name: str) -> Person | None:
        """A person by name or HA person entity: exact first, then first name."""
        wanted = " ".join(name.casefold().split())
        for person in self.people.values():
            if wanted in (person.name.casefold(), (person.person_entity_id or "").casefold()):
                return person
        first = [
            p for p in self.people.values()
            if p.name.casefold().split()[:1] == wanted.split()[:1]
        ]
        return first[0] if len(first) == 1 else None

    @callback
    def async_people_changed(self) -> None:
        """People were added, renamed, linked or removed."""
        self.async_check_links()
        async_dispatcher_send(self.hass, SIGNAL_PEOPLE)

    @callback
    def async_check_links(self) -> None:
        """Household members must be linked to a Home Assistant person."""
        for person in self.people.values():
            issue_id = f"{ISSUE_LINK_PERSON}_{person.id}"
            if person.guest or person.person_entity_id:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            else:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_LINK_PERSON,
                    translation_placeholders={"name": person.name},
                    learn_more_url="/libreecho#voices",
                )
        # Issues of people who are gone.
        for (domain, issue_id) in list(ir.async_get(self.hass).issues):
            if domain == DOMAIN and issue_id.startswith(f"{ISSUE_LINK_PERSON}_"):
                if issue_id.removeprefix(f"{ISSUE_LINK_PERSON}_") not in self.people:
                    ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    # -- turns -----------------------------------------------------------

    async def async_turn(self, user_input: ConversationInput) -> Turn:
        """Work out who said this request (waits briefly for voice ID)."""
        result: SpeakerResult | None = None
        if self.speaker.enabled:
            try:
                result = await self.speaker.async_result_for(
                    user_input.text, user_input.device_id
                )
            except Exception:
                # Voice ID is an extra: the request is answered whatever it does.
                _LOGGER.exception("Voice ID failed; answering without it")
        turn = self.judge(user_input, result)
        self.speaker.async_publish(user_input.device_id, result, confidence=turn.confidence)
        if turn.device_id:
            self._turns[turn.device_id] = turn
        return turn

    def judge(self, user_input: ConversationInput, result: SpeakerResult | None) -> Turn:
        """Voice ID's result, plus the conversation so far, as one answer."""
        turn = Turn(user_input.device_id, user_input.text)
        turn.conversation_id = user_input.conversation_id
        self._where(turn)
        if result is not None:
            turn.score = result.score
            turn.clip_id = result.clip_id
            turn.heard = result.heard
        settings = self.speaker.settings
        if result is not None and result.person is not None:
            turn.person = result.person
            turn.confidence = GUEST if result.person.guest else KNOWN
        elif (
            result is not None
            and result.heard
            and result.guess is not None
            and result.score is not None
            and result.score >= float(settings["threshold"]) - PROBABLY_BAND
        ):
            turn.person = result.guess
            turn.confidence = GUEST if result.guess.guest else PROBABLY
        before = self._conversation(user_input.conversation_id)
        turn.follow_up = before is not None
        if before is not None and (earlier := self.person(before.person_id)) is not None:
            same = turn.person is None or turn.person.id == earlier.id
            unsure = turn.confidence in (UNKNOWN, PROBABLY)
            if same and unsure:
                # A short "yes", or an unsure answer about the same person:
                # still them.
                turn.person = earlier
                turn.confidence = before.confidence
                turn.claimed = before.claimed
        return turn

    def _conversation(self, conversation_id: str | None) -> _Conversation | None:
        if not conversation_id:
            return None
        found = self._conversations.get(conversation_id)
        if found is None or time.monotonic() - found.at > FOLLOW_UP_SECONDS:
            return None
        return found

    def _where(self, turn: Turn) -> None:
        if not turn.device_id:
            return
        device = dr.async_get(self.hass).async_get(turn.device_id)
        if device is not None:
            turn.area_id = device.area_id
            turn.device_name = device.name_by_user or device.name

    def current(self, device_id: str | None) -> Turn | None:
        """The request being answered on this device, if recent."""
        turn = self._turns.get(device_id or "")
        if turn is None or time.monotonic() - turn.at > TURN_SECONDS:
            return None
        return turn

    @callback
    def async_claim(self, device_id: str | None, person: Person) -> Turn | None:
        """Someone said who they are ("it's Enrie").

        It holds for the rest of the conversation as "probably", and the held
        clip is suggested as them on the Voices page. It never teaches voice
        ID by itself: someone has to confirm the clip.
        """
        turn = self.current(device_id)
        if turn is None:
            return None
        turn.person = person
        turn.confidence = GUEST if person.guest else PROBABLY
        turn.claimed = True
        if turn.clip_id and (clip := self.speaker.store.data.clips.get(turn.clip_id)):
            clip.guess_id = person.id
            self.speaker.store.save()
        if turn.device_id:
            self.speaker.confidence[turn.device_id] = turn.confidence
        # If the turn has already been answered, its conversation still learns it.
        if turn.conversation_id and (before := self._conversation(turn.conversation_id)):
            before.person_id = person.id
            before.confidence = turn.confidence
            before.claimed = True
        return turn

    @callback
    def async_finish(self, turn: Turn, result: ConversationResult) -> None:
        """Remember the conversation, where they were heard, and the history line."""
        turn.conversation_id = result.conversation_id or turn.conversation_id
        if turn.conversation_id:
            self._conversations[turn.conversation_id] = _Conversation(
                turn.person.id if turn.person else None,
                turn.confidence,
                turn.claimed,
                time.monotonic(),
            )
            self._forget_old_conversations()
        if turn.household and turn.device_id and turn.person is not None:
            self.last_heard[turn.person.id] = {
                "device_id": turn.device_id,
                "device_name": turn.device_name,
                "area_id": turn.area_id,
                "when": turn.when,
                "confidence": turn.confidence,
            }
            async_dispatcher_send(self.hass, SIGNAL_LAST_HEARD.format(turn.person.id))
        speech = result.response.speech.get("plain", {}).get("speech", "")
        self.history.append(
            {
                "when": turn.when,
                "device_id": turn.device_id,
                "device_name": turn.device_name,
                "area": _area_name(self.hass, turn.area_id),
                "person_id": turn.person.id if turn.person else None,
                "name": turn.person.name if turn.person else None,
                "confidence": turn.confidence,
                "score": None if turn.score is None else round(turn.score, 3),
                "follow_up": turn.follow_up,
                "claimed": turn.claimed,
                "text": turn.text[:TEXT_MAX],
                "reply": speech[:TEXT_MAX],
            }
        )
        self.prune()
        self.save()

    def _forget_old_conversations(self) -> None:
        cutoff = time.monotonic() - FOLLOW_UP_SECONDS
        self._conversations = {k: v for k, v in self._conversations.items() if v.at >= cutoff}

    # -- where people are ------------------------------------------------

    def nearest_device(self, person_id: str, within: timedelta | None = None) -> str | None:
        """The device this person was last heard on, if within ``within``."""
        heard = self.last_heard.get(person_id)
        if heard is None:
            return None
        if within is not None:
            when = dt_util.parse_datetime(heard["when"])
            if when is None or dt_util.utcnow() - when > within:
                return None
        return heard["device_id"]

    # -- for the assistant -----------------------------------------------

    def prompt_line(self, turn: Turn) -> str:
        """The line the conversation agent is given about who is speaking.

        A line is sent every turn, even when nothing is known, because some
        agents reuse the previous turn's extra prompt when none is given.
        """
        if not self.speaker.enabled:
            return "Who is speaking is not known for this request."
        person = turn.person
        if turn.confidence == GUEST:
            return (
                "The person speaking sounds like a guest, not someone who lives here. "
                "Don't share anything meant only for one person in the household. "
                f"{CURRENT} {PROOF_WARNING}"
            )
        if person is None:
            if not turn.heard and not turn.follow_up:
                return "Who is speaking is not known for this request."
            return (
                "The person speaking has not been recognised by voice for this request. "
                "Do not guess who it is. If a request depends on who they are, ask them."
            )
        entity = f" (Home Assistant person: {person.person_entity_id})" if person.person_entity_id else ""
        call = person.call_name or person.name
        if turn.confidence == PROBABLY:
            how = "said they are" if turn.claimed else "is probably"
            line = (
                f"The person speaking {how} {person.name}{entity}, but voice recognition "
                "isn't sure. You can call them "
                f"{call}. If a request depends on who they are, check with them first. "
                f"{CURRENT} {PROOF_WARNING}"
            )
        else:
            line = (
                f"The person speaking is {person.name}{entity}. {CURRENT} "
                f"You can call them {call}. {PROOF_WARNING}"
            )
        if person.reply_style == "short":
            line += f" {call} prefers short replies."
        elif person.reply_style == "chatty":
            line += f" {call} likes fuller, chattier replies."
        return line


def _area_name(hass: HomeAssistant, area_id: str | None) -> str | None:
    if not area_id:
        return None
    area = ar.async_get(hass).async_get_area(area_id)
    return area.name if area else None


def turn_json(turn: Turn) -> dict[str, Any]:
    data = asdict(turn)
    data["person"] = (
        {"id": turn.person.id, "name": turn.person.name, "person_entity_id": turn.person.person_entity_id}
        if turn.person
        else None
    )
    return data
