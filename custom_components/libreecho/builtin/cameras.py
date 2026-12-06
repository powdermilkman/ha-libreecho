"""Cameras: "what's on the driveway camera?" looks at a snapshot and says.

- The ``look`` tool takes a camera by name, alias or area ("driveway",
  "back garden"), or ``all``, plus an optional question ("is the garage door
  open?"). It sends the snapshot to the **vision** model role (an AI Task
  entity whose model can see images) and returns a short description for the
  voice model to say.
- Snapshots never leave Home Assistant except to that model. Home Assistant
  fetches each into a temporary file for the one task and deletes it
  straight after; LibreEcho keeps nothing.
- Cameras exposed to Assist are the ones it may use. While none are exposed
  it may use any camera, so it works before anything is set up. ``all``
  looks at up to four cameras, one per area.
- Guests get no tool. Works through the Assist API, so any voice hardware and
  any conversation agent can use it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .. import models
from ..plugins import LibreEchoPlugin, PluginTool

_LOGGER = logging.getLogger(__name__)

ALL = "all"
MAX_CAMERAS = 4
TIMEOUT = 40
WORD_RE = re.compile(r"[a-z0-9]+")
IGNORE = frozenset({"the", "camera", "cam", "cameras", "feed", "on", "in", "at", "of", "a"})

INSTRUCTIONS = (
    "You are looking at a still snapshot from a home security camera ({cameras}) for "
    "someone asking a voice assistant. {question}Answer in one to three short spoken "
    "sentences, no lists or markdown. Say what matters: people, vehicles, animals, "
    "parcels, open doors or gates, anything unusual. If nothing is happening, say so "
    "briefly. Never guess who someone is; describe them instead. If the picture is "
    "dark, blurred or blank, say you can't see much."
)


@dataclass
class Camera:
    entity_id: str
    name: str
    area: str | None
    names: list[str]
    available: bool


def _words(text: str) -> set[str]:
    return set(WORD_RE.findall(text.casefold())) - IGNORE


class Look(PluginTool):
    name = "look"
    description = (
        "Looks at a live snapshot from a security camera and describes what it sees. Use "
        "when someone asks what a camera shows, who or what is outside, whether a door, "
        "gate or car is there. camera: the camera's name or area (e.g. 'driveway'), or "
        "'all'. question: what they want to know, if anything specific. Say the "
        "description you get back in your own words."
    )
    parameters = vol.Schema(
        {
            vol.Optional("camera"): str,
            vol.Optional("question"): str,
        }
    )

    async def async_run(self, turn, args, llm_context) -> dict[str, Any]:
        plugin: CamerasPlugin = self.plugin  # type: ignore[assignment]
        return await plugin.async_look(
            str(args.get("camera") or "").strip(),
            str(args.get("question") or "").strip()[:300],
            turn.area_id if turn is not None else None,
        )


class CamerasPlugin(LibreEchoPlugin):
    key = "cameras"
    name = "Cameras"
    description = "Describes what a camera sees, using the vision model."
    version = "1.0"
    builtin = True

    def tools(self, turn) -> list:
        if not any(True for _ in self.api.hass.states.async_entity_ids("camera")):
            return []
        if turn is not None and turn.person is not None and turn.person.guest:
            return []
        return [Look(self)]

    # -- which cameras ---------------------------------------------------------

    def cameras(self) -> list[Camera]:
        """The cameras the assistant may use: exposed ones, else all."""
        hass: HomeAssistant = self.api.hass
        ents = er.async_get(hass)
        areas = ar.async_get(hass)
        devices = dr.async_get(hass)
        out: list[Camera] = []
        for state in hass.states.async_all("camera"):
            entry = ents.async_get(state.entity_id)
            area_id = entry.area_id if entry else None
            if entry and not area_id and entry.device_id:
                device = devices.async_get(entry.device_id)
                area_id = device.area_id if device else None
            area = areas.async_get_area(area_id) if area_id else None
            names = [state.name]
            if entry:
                names += [a for a in entry.aliases if isinstance(a, str)]
            out.append(
                Camera(
                    entity_id=state.entity_id,
                    name=state.name,
                    area=area.name if area else None,
                    names=names,
                    available=state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN),
                )
            )
        exposed = [c for c in out if async_should_expose(hass, "conversation", c.entity_id)]
        return exposed or out

    def pick(self, wanted: str, area_id: str | None) -> tuple[list[Camera], list[Camera]]:
        """(cameras to look at, all candidates)."""
        cams = self.cameras()
        live = [c for c in cams if c.available]
        if wanted.casefold() in (ALL, "every camera", "all cameras", "everything"):
            chosen: list[Camera] = []
            seen: set[str | None] = set()
            for cam in sorted(live, key=lambda c: (c.area is None, len(c.name))):
                key = cam.area or cam.entity_id
                if key in seen:
                    continue
                seen.add(key)
                chosen.append(cam)
            return chosen[:MAX_CAMERAS], cams
        if not wanted:
            if len(live) == 1:
                return live, cams
            if area_id:
                area = ar.async_get(self.api.hass).async_get_area(area_id)
                here = [c for c in live if area and c.area == area.name]
                if len(here) == 1:
                    return here, cams
            return [], cams
        target = wanted.casefold().strip()
        words = _words(wanted)
        best: list[tuple[int, Camera]] = []
        for cam in live:
            score = 0
            if any(n.casefold() == target for n in cam.names) or cam.entity_id == target:
                score = 100
            elif cam.area and cam.area.casefold() == target:
                score = 80
            elif words:
                name_words = set().union(*(_words(n) for n in cam.names), _words(cam.entity_id.split(".", 1)[1]))
                area_words = _words(cam.area or "")
                hits = len(words & name_words) * 2 + len(words & area_words)
                if words <= name_words | area_words:
                    score = 40 + hits
                elif hits:
                    score = 10 + hits
            if score:
                best.append((score, cam))
        if not best:
            return [], cams
        best.sort(key=lambda sc: (-sc[0], len(sc[1].name), sc[1].entity_id))
        return [best[0][1]], cams

    # -- looking ---------------------------------------------------------------

    async def async_look(self, wanted: str, question: str, area_id: str | None) -> dict[str, Any]:
        hass = self.api.hass
        model = models.model_for(hass, models.VISION)
        if model is None or not models.takes_attachments(hass, model):
            return {
                "error": "No vision model is set. In LibreEcho's Configure, choose a Vision "
                "model: an AI Task entity whose model can see pictures."
            }
        chosen, cams = self.pick(wanted, area_id)
        if not chosen:
            names = sorted({c.name for c in cams if c.available})
            return {
                "error": "Which camera?" if not wanted else f"No camera called {wanted}",
                "cameras": names[:20],
            }
        label = ", ".join(c.name for c in chosen)
        ask = f"They asked: {question}. " if question else ""
        try:
            async with asyncio.timeout(TIMEOUT):
                text = await self.api.async_ask_model(
                    models.VISION,
                    "Describe what you see." if not question else question,
                    instructions=INSTRUCTIONS.format(cameras=label, question=ask),
                    attachments=[
                        {
                            "media_content_id": f"media-source://camera/{c.entity_id}",
                            "media_content_type": "image/jpeg",
                        }
                        for c in chosen
                    ],
                )
        except TimeoutError:
            return {"error": f"The {label} camera took too long to describe"}
        except HomeAssistantError as err:
            _LOGGER.warning("Could not describe %s: %s", label, err)
            return {"error": f"Couldn't get a picture from {label}: {err}"}
        if not isinstance(text, str) or not text.strip():
            return {"error": "The vision model gave no answer"}
        return {"camera": label, "description": text.strip()}
