"""People, their voiceprints, and the clips waiting for a name.

Everything stays on Home Assistant: the records in .storage (a Store) and the
held audio as WAV files under config/libreecho/clips. A clip nobody has named
is deleted after seven days with its audio. A named clip keeps its voiceprint
for matching; its audio is kept so the person can listen back and remove a
wrong one, and is deleted with the clip or the person.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
import uuid
import wave

import numpy as np

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .embedder import normalise

STORAGE_KEY = "libreecho.speakers"
STORAGE_VERSION = 1
UNNAMED_DAYS = 7
# The most unnamed clips kept for "Who's this?"; each is up to 15 s of audio
# (about 0.5 MB), so a busy house cannot fill the disk within the seven days.
UNNAMED_MAX = 60
SAVE_DELAY = 2

DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "hold_unknown": True,
    "threshold": 0.5,
    "margin": 0.08,
}


@dataclass
class Person:
    """Someone the household named on the Voices page."""

    id: str
    name: str
    person_entity_id: str | None = None
    guest: bool = False
    # Preferences (People layer): what to call them, and "short", "normal"
    # or "chatty" replies.
    call_name: str | None = None
    reply_style: str = "normal"
    # How to say the name they're called, spelled the way it sounds
    # ("En-ree"), for spoken replies (pronounce.py).
    pronunciation: str | None = None


@dataclass
class Clip:
    """One command's voiceprint, and its audio while it is held."""

    id: str
    created: str
    voiceprint: list[float]
    model: str
    device_id: str | None = None
    device_name: str | None = None
    text: str = ""
    person_id: str | None = None
    guess_id: str | None = None
    score: float | None = None
    audio: bool = False


@dataclass
class SpeakerData:
    """The whole store."""

    settings: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_SETTINGS))
    people: dict[str, Person] = field(default_factory=dict)
    clips: dict[str, Clip] = field(default_factory=dict)


class SpeakerStore:
    """Loads, changes and saves SpeakerData and the clip audio."""

    def __init__(self, hass: HomeAssistant, clip_dir: Path) -> None:
        self.hass = hass
        self.clip_dir = clip_dir
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.data = SpeakerData()

    async def async_load(self) -> None:
        raw = await self._store.async_load() or {}
        settings = dict(DEFAULT_SETTINGS)
        settings.update(raw.get("settings", {}))
        self.data = SpeakerData(
            settings=settings,
            people={p["id"]: Person(**p) for p in raw.get("people", [])},
            clips={c["id"]: Clip(**c) for c in raw.get("clips", [])},
        )

    def _raw(self) -> dict[str, Any]:
        return {
            "settings": self.data.settings,
            "people": [asdict(p) for p in self.data.people.values()],
            "clips": [asdict(c) for c in self.data.clips.values()],
        }

    def save(self) -> None:
        self._store.async_delay_save(self._raw, SAVE_DELAY)

    async def async_flush(self) -> None:
        await self._store.async_save(self._raw())

    # -- people ---------------------------------------------------------

    def add_person(self, name: str, guest: bool = False) -> Person:
        person = Person(id=uuid.uuid4().hex, name=name.strip(), guest=guest)
        self.data.people[person.id] = person
        self.save()
        return person

    def update_person(self, person_id: str, **changes: Any) -> Person:
        person = self.data.people[person_id]
        for key, value in changes.items():
            setattr(person, key, value.strip() if key == "name" else value)
        self.save()
        return person

    async def async_delete_person(self, person_id: str) -> None:
        self.data.people.pop(person_id)
        gone = [c.id for c in self.data.clips.values() if c.person_id == person_id]
        for clip in self.data.clips.values():
            if clip.guess_id == person_id:
                clip.guess_id = None
        await self.async_delete_clips(gone)

    def clips_of(self, person_id: str) -> list[Clip]:
        return [c for c in self.data.clips.values() if c.person_id == person_id]

    def voiceprints(self, model: str) -> dict[str, np.ndarray]:
        """Each person's mean voiceprint from their named clips of this model."""
        grouped: dict[str, list[list[float]]] = {}
        for clip in self.data.clips.values():
            if clip.person_id and clip.model == model:
                grouped.setdefault(clip.person_id, []).append(clip.voiceprint)
        return {
            pid: normalise(np.mean(np.asarray(prints, dtype=np.float32), axis=0))
            for pid, prints in grouped.items()
            if pid in self.data.people
        }

    # -- clips ----------------------------------------------------------

    async def async_add_clip(
        self,
        voiceprint: np.ndarray,
        model: str,
        *,
        pcm: bytes | None,
        rate: int,
        text: str,
        guess_id: str | None,
        score: float | None,
    ) -> Clip:
        clip = Clip(
            id=uuid.uuid4().hex,
            created=dt_util.utcnow().isoformat(),
            voiceprint=[round(float(x), 5) for x in voiceprint],
            model=model,
            text=text,
            guess_id=guess_id,
            score=None if score is None else round(score, 3),
            audio=pcm is not None,
        )
        if pcm is not None:
            await self.hass.async_add_executor_job(self._write_wav, clip.id, pcm, rate)
        self.data.clips[clip.id] = clip
        extra = [c.id for c in self.unnamed()[UNNAMED_MAX:]]
        if extra:
            await self.async_delete_clips(extra)
        self.save()
        return clip

    def audio_path(self, clip_id: str) -> Path:
        return self.clip_dir / f"{clip_id}.wav"

    def _write_wav(self, clip_id: str, pcm: bytes, rate: int) -> None:
        self.clip_dir.mkdir(parents=True, exist_ok=True)
        with wave.open(str(self.audio_path(clip_id)), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            out.writeframes(pcm)

    def label(self, clip_ids: list[str], person_id: str | None) -> None:
        for clip_id in clip_ids:
            self.data.clips[clip_id].person_id = person_id
        self.save()

    async def async_delete_clips(self, clip_ids: list[str]) -> None:
        paths = []
        for clip_id in clip_ids:
            clip = self.data.clips.pop(clip_id, None)
            if clip is not None and clip.audio:
                paths.append(self.audio_path(clip_id))
        await self.hass.async_add_executor_job(_unlink, paths)
        self.save()

    def unnamed(self) -> list[Clip]:
        return sorted(
            (c for c in self.data.clips.values() if c.person_id is None),
            key=lambda c: c.created,
            reverse=True,
        )

    async def async_clean(self, now: datetime | None = None) -> int:
        """Delete unnamed clips older than seven days; returns how many."""
        cutoff = (now or dt_util.utcnow()) - timedelta(days=UNNAMED_DAYS)
        old = [
            c.id
            for c in self.data.clips.values()
            if c.person_id is None and dt_util.parse_datetime(c.created) < cutoff
        ]
        if old:
            await self.async_delete_clips(old)
        return len(old)


def _unlink(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)
