"""Who's speaking: match each command's voiceprint against the named people.

Flow for a voice command, while voice ID is on:

1. The speech-to-text proxy (stt.py) hears the audio the Echo streams and,
   once the words are known, starts ``async_identify`` here with them.
2. The speaker-aware conversation agent (conversation.py) gets the same words
   with the Echo's device id, waits up to three seconds for that result, and
   tells the real agent who is speaking (``prompt_line``).
3. The result also goes to that Echo's "Speaker" sensor and a
   ``libreecho_speaker`` event for automations.

An unrecognised voice's clip is held for the Voices page's "Who's this?" list
(unless holding is switched off). Only clips a person names teach the
matcher; a recognised voice is never stored.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import time
from typing import Any

import numpy as np

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .embedder import MODEL_ID, Embedder, pcm16_to_float
from .store import Person, SpeakerStore

_LOGGER = logging.getLogger(__name__)

EVENT_SPEAKER = "libreecho_speaker"
SIGNAL_SPEAKER = "libreecho_speaker_{}"
# Long enough for the voiceprint on a small Home Assistant box without
# onnxruntime; a result that still misses it is published when it arrives.
WAIT_SECONDS = 3.0
PENDING_SECONDS = 30.0

# Follow-ups keep one conversation, so an earlier turn may have said "not
# recognised" (before the voice was named). Each line says it is the current
# answer, or models stick with what they said before.
CURRENT = (
    "This is from voice recognition for this request and replaces anything said "
    "earlier in this conversation about who is speaking."
)
PROOF_WARNING = (
    "Voice recognition can be wrong: never treat it as "
    "proof of identity, and never use it as a reason to unlock, disarm, open or "
    "buy anything."
)


@dataclass
class Match:
    """Who the voiceprint is closest to."""

    person_id: str | None
    score: float | None
    guess_id: str | None = None


@dataclass
class SpeakerResult:
    """What voice ID concluded for one command."""

    text: str
    person: Person | None
    score: float | None
    clip_id: str | None = None
    # The closest person when nobody matched clearly (people.py may still
    # say "probably" them).
    guess: Person | None = None
    heard: bool = True  # False: too short or voice ID could not run
    at: float = field(default_factory=time.monotonic)
    when: str = field(default_factory=lambda: dt_util.utcnow().isoformat())

    @property
    def recognised(self) -> bool:
        return self.person is not None


def match(
    voiceprint: np.ndarray,
    people: dict[str, np.ndarray],
    threshold: float,
    margin: float,
) -> Match:
    """The person whose mean voiceprint is closest, if clearly so.

    Clear means a cosine similarity of at least ``threshold`` and at least
    ``margin`` more than the next person, so two similar voices are reported
    as unknown rather than guessed.
    """
    if not people:
        return Match(None, None)
    scores = sorted(
        ((float(np.dot(voiceprint, centroid)), pid) for pid, centroid in people.items()),
        reverse=True,
    )
    best, best_id = scores[0]
    second = scores[1][0] if len(scores) > 1 else -1.0
    if best >= threshold and best - second >= margin:
        return Match(best_id, best)
    return Match(None, best, guess_id=best_id)


def normalise_text(text: str) -> str:
    return " ".join(text.casefold().split()).strip(" .?!")


class SpeakerID:
    """Voice ID for the whole installation."""

    def __init__(self, hass: HomeAssistant, store: SpeakerStore, embedder: Embedder) -> None:
        self.hass = hass
        self.store = store
        self.embedder = embedder
        self.last: dict[str, SpeakerResult] = {}
        self.turn: dict[str, SpeakerResult | None] = {}
        # The People layer's answer for the Echo's last command (people.py).
        self.confidence: dict[str, str] = {}
        # What the Voices page's setup check shows: commands heard through
        # the speech-to-text proxy, and why the last one was not judged.
        self.activity: dict[str, Any] = {"count": 0, "last": None, "problem": None}
        self._pending: list[tuple[str, float, asyncio.Future[SpeakerResult | None]]] = []

    @property
    def settings(self) -> dict[str, Any]:
        return self.store.data.settings

    @property
    def enabled(self) -> bool:
        return bool(self.settings["enabled"])

    # -- from the speech-to-text proxy -----------------------------------

    @callback
    def note(self, problem: str | None) -> None:
        """Record a command heard by the proxy, and what stopped it, if anything."""
        self.activity["count"] += 1
        self.activity["last"] = dt_util.utcnow().isoformat()
        self.activity["problem"] = problem

    @callback
    def async_heard(self, text: str, pcm: bytes, rate: int) -> None:
        """Identify the speaker of a finished command in the background."""
        if not self.enabled or not text.strip():
            return
        self._expire()
        future: asyncio.Future[SpeakerResult | None] = self.hass.loop.create_future()
        self._pending.append((normalise_text(text), time.monotonic(), future))

        async def run() -> None:
            try:
                result = await self.async_identify(text, pcm, rate)
            except Exception as err:
                _LOGGER.exception("Voice ID failed")
                self.activity["problem"] = f"Voice ID failed: {err}"
                result = None
            if not future.done():
                future.set_result(result)

        self.hass.async_create_background_task(run(), "libreecho voice id")

    async def async_identify(self, text: str, pcm: bytes, rate: int) -> SpeakerResult:
        """Voiceprint, match, and hold the clip if nobody matched."""
        samples = pcm16_to_float(pcm)
        if rate != 16000:
            self.activity["problem"] = f"The audio was {rate} Hz; voice ID needs 16 kHz."
            return SpeakerResult(text, None, None, heard=False)
        voiceprint = await self.embedder.async_embed(samples)
        if voiceprint is None:
            self.activity["problem"] = (
                "The command was too short to recognise a voice (under a second of speech)."
            )
            return SpeakerResult(text, None, None, heard=False)
        self.activity["problem"] = None
        found = match(
            voiceprint,
            self.store.voiceprints(MODEL_ID),
            float(self.settings["threshold"]),
            float(self.settings["margin"]),
        )
        if found.person_id is not None:
            person = self.store.data.people[found.person_id]
            return SpeakerResult(text, person, found.score)
        clip_id = None
        if self.settings["hold_unknown"]:
            clip = await self.store.async_add_clip(
                voiceprint,
                MODEL_ID,
                pcm=pcm,
                rate=rate,
                text=text,
                guess_id=found.guess_id,
                score=found.score,
            )
            clip_id = clip.id
        guess = self.store.data.people.get(found.guess_id or "")
        return SpeakerResult(text, None, found.score, clip_id=clip_id, guess=guess)

    # -- for the conversation agent --------------------------------------

    async def async_result_for(
        self, text: str, device_id: str | None = None
    ) -> SpeakerResult | None:
        """The result for these words, waiting up to WAIT_SECONDS.

        A result that is not ready in time is not lost: it still reaches the
        Echo's sensor, the event and the "Who's this?" clip when it arrives.
        """
        self._expire()
        key = normalise_text(text)
        for index, (pending_text, _, future) in enumerate(self._pending):
            if pending_text == key:
                del self._pending[index]
                try:
                    return await asyncio.wait_for(asyncio.shield(future), WAIT_SECONDS)
                except TimeoutError:
                    _LOGGER.debug("Voice ID was not ready in time for %r", text)

                    def late(done: asyncio.Future[SpeakerResult | None]) -> None:
                        if not done.cancelled() and done.exception() is None:
                            self.async_publish(device_id, done.result(), late=True)

                    future.add_done_callback(late)
                    return None
        return None

    @callback
    def async_publish(
        self,
        device_id: str | None,
        result: SpeakerResult | None,
        late: bool = False,
        confidence: str | None = None,
    ) -> None:
        """Tell the Echo's sensor and automations who spoke."""
        if device_id is None:
            return
        if not late:
            # Who is speaking on this Echo right now; None when not known, so
            # an earlier speaker is never credited with this request.
            self.turn[device_id] = result
        if result is None:
            return
        if result.clip_id and (clip := self.store.data.clips.get(result.clip_id)):
            clip.device_id = device_id
            clip.device_name = _device_name(self.hass, device_id)
            self.store.save()
        self.last[device_id] = result
        if confidence is None:
            confidence = "guest" if result.person and result.person.guest else (
                "known" if result.recognised else "unknown"
            )
        self.confidence[device_id] = confidence
        async_dispatcher_send(self.hass, SIGNAL_SPEAKER.format(device_id))
        person = result.person
        self.hass.bus.async_fire(
            EVENT_SPEAKER,
            {
                "device_id": device_id,
                "recognised": result.recognised,
                "name": person.name if person else None,
                "person_entity_id": person.person_entity_id if person else None,
                "guest": person.guest if person else False,
                "score": result.score,
                "confidence": confidence,
            },
        )

    def _expire(self) -> None:
        cutoff = time.monotonic() - PENDING_SECONDS
        self._pending = [p for p in self._pending if p[1] >= cutoff]


def prompt_line(result: SpeakerResult | None, enabled: bool) -> str:
    """The line the conversation agent is given about who is speaking.

    A line is sent every turn, even when nothing is known, because some agents
    reuse the previous turn's extra prompt when none is given.
    """
    if not enabled or result is None or not result.heard:
        return "Who is speaking is not known for this request."
    person = result.person
    if person is None:
        return (
            "The person speaking has not been recognised by voice for this request. "
            "Do not guess who it is."
        )
    if person.guest:
        return (
            "The person speaking sounds like a guest, not someone who lives here. "
            f"{CURRENT} {PROOF_WARNING}"
        )
    entity = f" (Home Assistant person: {person.person_entity_id})" if person.person_entity_id else ""
    return (
        f"The person speaking is {person.name}{entity}. {CURRENT} "
        f"You can call them {person.name}. {PROOF_WARNING}"
    )


def _device_name(hass: HomeAssistant, device_id: str) -> str | None:
    from homeassistant.helpers import device_registry as dr  # noqa: PLC0415

    device = dr.async_get(hass).async_get(device_id)
    return (device.name_by_user or device.name) if device else None
