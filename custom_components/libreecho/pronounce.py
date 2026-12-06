"""Saying people's names right.

Each person on the Voices page can have a "say it as" spelling: the name they
are called (their "call them" name, else their first name) written the way it
sounds, like "En-ree" for Enrie. Text-to-speech engines read plain text, and
most (Home Assistant Cloud, Piper, Google Translate) take no phoneme markup,
so a respelling is the one thing that works with every engine.

The swap happens only in what is spoken, so the reply text in the Assist
dialog and the History tab keeps the real spelling: in the "Names said right"
text-to-speech engine (tts.py) for assistant replies on any satellite, and in
the Echo adapter for announcements the Echo speaks with its own voice
(adapters.py). Words are matched whole and in any case, so
"Enrie's" becomes "En-ree's" and "Henrietta" is left alone.

Replies can arrive a few words at a time (Home Assistant streams the
assistant's words into text-to-speech as they are written), and a name can be
split between two pieces. ``Respeller.stream`` holds back the last few words
until it knows they can't be the start of a name.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterable, Iterable
from dataclasses import dataclass
import hashlib
import re

from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .speaker.store import Person

PRONUNCIATION_MAX = 64


def spoken_name(person: Person) -> str:
    """The name the assistant says to them: "call them" name, else first name."""
    if person.call_name:
        return person.call_name
    parts = person.name.split()
    return parts[0] if parts else person.name


def respeller(hass: HomeAssistant) -> Respeller:
    """The household's spellings as they are now."""
    people = hass.data.get(DOMAIN, {}).get("people")
    return Respeller.for_people(people.people.values() if people else ())


@dataclass(frozen=True)
class Respeller:
    """Swaps names for how they sound, in whole words, any case."""

    rules: tuple[tuple[str, str], ...]

    @classmethod
    def for_people(cls, people: Iterable[Person]) -> Respeller:
        found: dict[str, tuple[str, str]] = {}
        for person in people:
            say = (person.pronunciation or "").strip()
            name = spoken_name(person).strip()
            if say and name and say.casefold() != name.casefold():
                found[name.casefold()] = (name, say)
        # Longest first, so "Mary Ann" wins over "Mary".
        return cls(tuple(sorted(found.values(), key=lambda r: (-len(r[0]), r[0]))))

    @property
    def key(self) -> str:
        """Changes whenever a spelling does, so cached audio isn't reused."""
        if not self.rules:
            return ""
        raw = "\n".join(f"{name}\t{say}" for name, say in self.rules)
        return hashlib.sha256(raw.encode()).hexdigest()[:12]

    @property
    def _pattern(self) -> re.Pattern[str] | None:
        if not self.rules:
            return None
        names = "|".join(r"\s+".join(map(re.escape, n.split())) for n, _ in self.rules)
        return re.compile(rf"(?<!\w)(?:{names})(?!\w)", re.IGNORECASE)

    @property
    def _words(self) -> int:
        return max((len(n.split()) for n, _ in self.rules), default=0)

    def _say(self, match: re.Match[str]) -> str:
        heard = " ".join(match.group(0).split()).casefold()
        for name, say in self.rules:
            if name.casefold() == heard:
                return say
        return match.group(0)

    def respell(self, text: str) -> str:
        pattern = self._pattern
        return pattern.sub(self._say, text) if pattern else text

    async def stream(self, pieces: AsyncIterable[str]) -> AsyncGenerator[str]:
        """``respell`` for text that arrives in pieces."""
        pattern = self._pattern
        if pattern is None:
            async for piece in pieces:
                yield piece
            return
        words = self._words
        held = ""
        async for piece in pieces:
            held += piece
            cut = _cut(held, words)
            # A name that runs over the cut waits with the rest.
            for match in pattern.finditer(held):
                if match.start() < cut < match.end():
                    cut = match.start()
                    break
            if cut > 0:
                yield pattern.sub(self._say, held[:cut])
                held = held[cut:]
        if held:
            yield pattern.sub(self._say, held)


_WORD_START = re.compile(r"(?<!\w)\w")


def _cut(text: str, words: int) -> int:
    """Where the last ``words`` words begin; they may still be growing."""
    starts = [m.start() for m in _WORD_START.finditer(text)]
    if len(starts) < words:
        return 0
    return starts[-words]
