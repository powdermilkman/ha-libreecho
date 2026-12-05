"""Memory: what the assistant remembers about the household.

- "Remember that Enrie is allergic to cats" saves a memory at once (the
  ``remember`` tool); "forget that" removes it (``forget``).
- After each household request, the background model (when it is an AI Task
  entity) may pick out lasting facts worth keeping. They are saved
  at once too, and can be seen and deleted on the Memories tab.
- Each memory may be about a person, but every memory is open to the whole
  household. The model sets an expiry when a fact is short-lived ("in Leeds
  this week").
- Memories reach the model as a context line: all of them while they are
  few, otherwise the speaker's, the ones sharing words with the request, and
  the newest, within the line's budget. Guests and unknown voices get none.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import timedelta
import logging
import re
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .. import models
from ..const import DOMAIN, STATIC_URL
from ..plugins import ContextLine, LibreEchoPlugin, PanelTab, PluginTool

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.memories"
TEXT_MAX = 200
MAX_MEMORIES = 500
ALL_WHEN_AT_MOST = 25
LINE_BUDGET = 900
AUTO_MIN_CHARS = 15
WORD_RE = re.compile(r"[a-z0-9']+")
STOP = frozenset(
    "a an and are as at be but by do for from has have he her his i in is it its me my "
    "of on or our she so that the their them they this to was we what when where who "
    "will with you your".split()
)

AUTO_INSTRUCTIONS = (
    "You keep a household assistant's long-term memory. From the exchange below, list "
    "only lasting facts worth remembering about the people who live here: preferences, "
    "plans, routines, important dates, names of friends and pets. Not questions, small "
    "talk, device commands or anything already known. Write each fact as one short "
    "sentence in the third person with the person's name. Give days when it stops being "
    "true (for example 7 for 'this week'), else 0. Usually there is nothing: return an "
    "empty list."
)
AUTO_STRUCTURE = {
    "memories": {
        "description": "Facts to remember; usually empty.",
        "selector": {"object": {"multiple": True, "fields": {
            "text": {"selector": {"text": {}}},
            "days": {"selector": {"number": {"min": 0, "max": 3650}}},
        }}},
    }
}


def _words(text: str) -> set[str]:
    return {w for w in WORD_RE.findall(text.casefold()) if w not in STOP and len(w) > 2}


@dataclass
class Memory:
    id: str
    text: str
    person_id: str | None = None
    created: str = field(default_factory=lambda: dt_util.utcnow().isoformat())
    expires: str | None = None
    source: str = "said"  # said | auto | page

    def expired(self, now) -> bool:
        when = dt_util.parse_datetime(self.expires) if self.expires else None
        return when is not None and when <= now


class MemoryPlugin(LibreEchoPlugin):
    key = "memory"
    name = "Memory"
    description = "Remembers what the household tells it, and lasting facts it hears."
    version = "1.0"
    builtin = True

    def __init__(self) -> None:
        self.memories: dict[str, Memory] = {}
        self._store: Store | None = None

    # -- storage ---------------------------------------------------------------

    async def async_setup(self, api) -> None:
        await super().async_setup(api)
        hass = api.hass
        self._store = Store(hass, 1, STORAGE_KEY)
        raw = await self._store.async_load() or {}
        known = set(Memory.__dataclass_fields__)
        self.memories = {
            m["id"]: Memory(**{k: v for k, v in m.items() if k in known})
            for m in raw.get("memories", [])
        }
        data = hass.data.setdefault(DOMAIN, {})
        if not data.get("memory_ws"):
            for command in (ws_list, ws_add, ws_delete):
                websocket_api.async_register_command(hass, command)
            data["memory_ws"] = True

    async def async_unload(self) -> None:
        if self._store is not None:
            await self._store.async_save(self._raw())

    def _raw(self) -> dict[str, Any]:
        return {"memories": [asdict(m) for m in self.memories.values()]}

    def save(self) -> None:
        if self._store is not None:
            self._store.async_delay_save(self._raw, 1)

    def current(self) -> list[Memory]:
        now = dt_util.utcnow()
        gone = [m.id for m in self.memories.values() if m.expired(now)]
        for memory_id in gone:
            del self.memories[memory_id]
        if gone:
            self.save()
        return sorted(self.memories.values(), key=lambda m: m.created)

    def add(self, text: str, person_id: str | None, days: float | None = None, source: str = "said") -> Memory | None:
        text = " ".join(text.split())[:TEXT_MAX].strip()
        if not text:
            return None
        wanted = _words(text)
        for memory in self.current():
            if memory.text.casefold() == text.casefold() or (wanted and _words(memory.text) == wanted):
                return memory  # already known
        expires = None
        if days:
            expires = (dt_util.utcnow() + timedelta(days=float(days))).isoformat()
        memory = Memory(uuid.uuid4().hex, text, person_id, expires=expires, source=source)
        self.memories[memory.id] = memory
        while len(self.memories) > MAX_MEMORIES:
            oldest = min(self.memories.values(), key=lambda m: m.created)
            del self.memories[oldest.id]
        self.save()
        return memory

    def remove(self, ids: list[str]) -> None:
        for memory_id in ids:
            self.memories.pop(memory_id, None)
        self.save()

    def matching(self, query: str) -> list[Memory]:
        """Memories sharing the most words with the query (all that tie for best)."""
        wanted = _words(query)
        if not wanted:
            return []
        scored = [(len(wanted & _words(m.text)), m) for m in self.current()]
        best = max((s for s, _ in scored), default=0)
        return [m for s, m in scored if s and s == best]

    def _name(self, person_id: str | None) -> str | None:
        if person_id is None:
            return None
        person = self.api.people.person(person_id)
        return person.name if person else None

    # -- the plugin ------------------------------------------------------------

    def person_fields(self):
        return []

    def panel(self) -> PanelTab:
        return PanelTab("memories", "Memories", f"{STATIC_URL}/memories.html")

    def tools(self, turn) -> list:
        if turn is not None and not turn.household:
            return []
        return [Remember(self), Forget(self)]

    async def async_context(self, turn) -> list[ContextLine]:
        if turn is None or not turn.household:
            return []
        memories = self.current()
        if not memories:
            return []
        if len(memories) > ALL_WHEN_AT_MOST:
            wanted = _words(turn.text or "")
            speaker = turn.person.id if turn.person else None

            def rank(m: Memory) -> tuple:
                return (len(wanted & _words(m.text)), m.person_id == speaker, m.created)

            memories = sorted(memories, key=rank, reverse=True)
        lines: list[str] = []
        used = 0
        for memory in memories:
            if used + len(memory.text) + 2 > LINE_BUDGET:
                break
            lines.append(memory.text)
            used += len(memory.text) + 2
        return [ContextLine("What you remember about this household: " + "; ".join(lines) + ".", 30)]

    async def async_after_turn(self, turn, result) -> None:
        if not turn.household or len(turn.text or "") < AUTO_MIN_CHARS:
            return
        reply = result.response.speech.get("plain", {}).get("speech", "") if result else ""
        name = turn.person.name if turn.person else "Someone"
        prompt = f"{name} said: {turn.text}\nThe assistant replied: {reply}"
        try:
            answer = await self.api.async_ask_model(
                models.BACKGROUND, prompt, instructions=AUTO_INSTRUCTIONS,
                structure=AUTO_STRUCTURE,
            )
        except Exception as err:  # noqa: BLE001 - background work must never surface
            # A conversation agent can't give structured answers; then only
            # explicit "remember" saves memories.
            _LOGGER.debug("Automatic memories skipped: %s", err)
            return
        for item in (answer or {}).get("memories") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                self.add(item["text"], turn.person.id if turn.person else None,
                         item.get("days") or None, source="auto")


class Remember(PluginTool):
    name = "remember"
    description = (
        "Save something to remember for the household, when asked to remember it "
        "('remember that...', 'don't forget...'). text is one short sentence in the third "
        "person with names ('Enrie is allergic to cats'). days: when it stops being true, "
        "if it is short-lived; leave out otherwise. Every household member can see memories."
    )
    parameters = vol.Schema({vol.Required("text"): str, vol.Optional("days"): vol.Coerce(float)})

    async def async_run(self, turn, args, llm_context) -> dict:
        plugin: MemoryPlugin = self.plugin
        person = turn.person.id if turn is not None and turn.person and turn.household else None
        memory = plugin.add(args["text"], person, args.get("days"))
        return {"remembered": memory.text if memory else None}


class Forget(PluginTool):
    name = "forget"
    description = (
        "Forget a memory when asked ('forget that...', 'that's not true any more'). "
        "about is a few words from it. Returns what was forgotten."
    )
    parameters = vol.Schema({vol.Required("about"): str})

    async def async_run(self, turn, args, llm_context) -> dict:
        plugin: MemoryPlugin = self.plugin
        found = plugin.matching(args["about"])
        if not found:
            return {"forgotten": [], "note": "Nothing like that is remembered."}
        if len(found) > 3:
            return {"forgotten": [], "note": "That matches too many memories; ask which one.",
                    "matches": [m.text for m in found[:5]]}
        plugin.remove([m.id for m in found])
        return {"forgotten": [m.text for m in found]}


# -- the Memories tab ----------------------------------------------------------


def _plugin(hass: HomeAssistant) -> MemoryPlugin | None:
    host = hass.data.get(DOMAIN, {}).get("plugins")
    plugin = host.plugins.get("memory") if host else None
    return plugin if plugin is not None and "memory" in host.running else None


@websocket_api.websocket_command({vol.Required("type"): "libreecho/memories/list"})
@callback
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    plugin = _plugin(hass)
    if plugin is None:
        connection.send_result(msg["id"], {"on": False, "memories": [], "people": []})
        return
    people = plugin.api.people.household()
    connection.send_result(msg["id"], {
        "on": True,
        "people": [{"id": p.id, "name": p.name} for p in people],
        "memories": [
            {**asdict(m), "person": plugin._name(m.person_id)}
            for m in reversed(plugin.current())
        ],
    })


@websocket_api.websocket_command({
    vol.Required("type"): "libreecho/memories/add",
    vol.Required("text"): vol.All(str, vol.Length(min=1, max=TEXT_MAX)),
    vol.Optional("person_id"): vol.Any(str, None),
    vol.Optional("days"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(0, 3650))),
})
@callback
def ws_add(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    plugin = _plugin(hass)
    if plugin is None:
        connection.send_error(msg["id"], "not_found", "The Memory plugin is off")
        return
    memory = plugin.add(msg["text"], msg.get("person_id"), msg.get("days"), source="page")
    connection.send_result(msg["id"], {"id": memory.id if memory else None})


@websocket_api.websocket_command({
    vol.Required("type"): "libreecho/memories/delete",
    vol.Required("memory_id"): str,
})
@callback
def ws_delete(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    plugin = _plugin(hass)
    if plugin is None:
        connection.send_error(msg["id"], "not_found", "The Memory plugin is off")
        return
    plugin.remove([msg["memory_id"]])
    connection.send_result(msg["id"], {})
