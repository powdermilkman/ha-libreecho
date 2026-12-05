"""The household inbox: notifications that glow until someone reads them.

Items live in the reminder store (reminders.py). This part shows and reads
the ones that glow:

- **Notifications** (from ``libreecho.notify``, the ``notify.libreecho``
  entity, or a calendar set to notify) glow on their devices, every voice
  device when none is named: amber, breathing, held back during do not
  disturb (the queue stays). On a LibreEcho Echo the count also goes to the
  Echo (``set_inbox``), so a short Action press reads them there.
- **A person's reminder** that nobody could pass on within 3 hours escalates
  and glows too.

Reading (the Action press, or "read my notifications" on any device) speaks
them oldest first with a count, and removes them, so a general notification
read on one Echo stops glowing on all of them.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Final

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .adapters import EchoAdapter, async_get_adapter, async_get_voice_devices
from .const import DOMAIN
from .devices import ESPHOME_DOMAIN, matches_object_id
from .reminders import NOTIFICATION, Reminder, ReminderStore

_LOGGER = logging.getLogger(__name__)

GLOW_NAME: Final = "inbox"
GLOW_COLOUR: Final = "#FFB000"
GLOW_EFFECT: Final = "breathe"
GLOW_BRIGHTNESS: Final = 60
ESCALATE_AFTER: Final = timedelta(hours=3)
REFRESH_EVERY: Final = timedelta(minutes=5)
INBOX_EVENT_OBJECT_ID: Final = "inbox"
EVENT_READ: Final = f"{DOMAIN}_inbox_read"


def _created(item: Reminder) -> datetime:
    return dt_util.parse_datetime(item.created) or dt_util.utcnow()


def inbox_speech(items: list[Reminder], people_names: dict[str, str]) -> str:
    """'You have 2 notifications. First: ... Next: ...'."""
    if not items:
        return "There's nothing in your inbox."
    lines = []
    for item in items:
        text = f"{item.title}: {item.text}" if item.title else item.text
        if item.person_id and item.kind != NOTIFICATION:
            text = f"for {people_names.get(item.person_id, 'someone')}, {text}"
        lines.append(text.rstrip(".") + ".")
    if len(lines) == 1:
        return f"You have one notification. {lines[0][0].upper()}{lines[0][1:]}"
    words = ["First", *["Next"] * (len(lines) - 2), "And last"]
    body = " ".join(f"{w}, {line}" for w, line in zip(words, lines, strict=True))
    return f"You have {len(lines)} notifications. {body}"


class Inbox:
    """Keeps every device's glow in step with what waits for it."""

    def __init__(self, hass: HomeAssistant, store: ReminderStore) -> None:
        self.hass = hass
        self.store = store
        self._shown: dict[str, int] = {}
        self._unsubs: list = []

    @callback
    def async_start(self) -> None:
        self.store.listeners.append(self._changed)
        self._unsubs.append(
            async_track_time_interval(self.hass, self._tick, REFRESH_EVERY)
        )
        self._unsubs.append(self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._state_changed))
        self._changed()

    @callback
    def async_stop(self) -> None:
        if self._changed in self.store.listeners:
            self.store.listeners.remove(self._changed)
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    # -- adding --------------------------------------------------------------

    def notify(
        self,
        text: str,
        *,
        title: str | None = None,
        person_id: str | None = None,
        device_ids: list[str] | None = None,
        kind: str = NOTIFICATION,
        source: str = "automation",
        key: str | None = None,
    ) -> Reminder:
        return self.store.add(
            person_id, text, None, kind=kind, source=source, title=title,
            device_ids=device_ids, key=key,
        )

    # -- reading -------------------------------------------------------------

    def waiting(self, device_id: str | None) -> list[Reminder]:
        if device_id is None:
            return sorted((r for r in self.store.items.values() if r.glows), key=_created)
        return self.store.glowing_for(device_id)

    async def async_read(self, device_id: str | None, *, speak: bool = True) -> str:
        """Speak (or just return) what waits for this device, and clear it."""
        items = self.waiting(device_id)
        people = self.hass.data.get(DOMAIN, {}).get("people")
        names = {p.id: p.name for p in people.household()} if people is not None else {}
        text = inbox_speech(items, names)
        if speak and device_id is not None and (adapter := async_get_adapter(self.hass, device_id)):
            try:
                await adapter.async_say(text)
            except HomeAssistantError as err:
                _LOGGER.warning("Could not read the inbox on %s: %s", adapter.name, err)
                return text
        if items:
            self.store.remove([r.id for r in items])
            self.hass.bus.async_fire(
                EVENT_READ, {"device_id": device_id, "count": len(items)}
            )
        return text

    # -- glow ------------------------------------------------------------------

    @callback
    def _changed(self) -> None:
        self.hass.async_create_task(self.async_refresh(), "libreecho inbox glow")

    async def _tick(self, _now=None) -> None:
        self.escalate()
        await self.async_refresh(force=True)

    def escalate(self) -> None:
        cutoff = dt_util.utcnow() - ESCALATE_AFTER
        changed = False
        for item in self.store.items.values():
            if item.person_id and not item.glows and _created(item) <= cutoff:
                item.escalated = True
                changed = True
        if changed:
            self.store.save()

    async def async_refresh(self, *, force: bool = False) -> None:
        """Glow where something waits, clear where nothing does.

        With force, glows are sent again, so a device that left do not
        disturb (or restarted) shows its glow within a few minutes.
        """
        api = self._api()
        for adapter in async_get_voice_devices(self.hass):
            count = len(self.store.glowing_for(adapter.device_id))
            if count == self._shown.get(adapter.device_id, 0) and not (force and count):
                continue
            if count:
                done = await api.async_glow(
                    [adapter], GLOW_NAME, GLOW_COLOUR, GLOW_EFFECT, GLOW_BRIGHTNESS
                )
                if not done and not api.in_dnd(adapter):
                    _LOGGER.debug("%s could not glow for the inbox", adapter.name)
            else:
                await api.async_clear_glow([adapter], GLOW_NAME)
            await self._echo_count(adapter, count)
            self._shown[adapter.device_id] = count

    async def _echo_count(self, adapter, count: int) -> None:
        if not isinstance(adapter, EchoAdapter) or not adapter.node:
            return
        service = f"{adapter.node}_set_inbox"
        if not self.hass.services.has_service(ESPHOME_DOMAIN, service):
            return
        try:
            await self.hass.services.async_call(
                ESPHOME_DOMAIN, service, {"count": min(count, 99)}, blocking=True
            )
        except HomeAssistantError as err:
            _LOGGER.debug("Could not tell %s the inbox count: %s", adapter.name, err)

    def _api(self):
        from .plugins.api import LibreEchoAPI  # noqa: PLC0415

        return LibreEchoAPI(self.hass, self.hass.data[DOMAIN]["plugins"], "inbox")

    # -- the Echo's Action press ---------------------------------------------

    @callback
    def _state_changed(self, event: Event) -> None:
        entity_id: str = event.data["entity_id"]
        if not entity_id.startswith("event."):
            return
        new = event.data.get("new_state")
        old = event.data.get("old_state")
        # Coming back online restores the last press; that is not a new one.
        if new is None or old is None or new.state == old.state or old.state == "unavailable":
            return
        pressed = dt_util.parse_datetime(new.state)
        if pressed is None or abs((dt_util.utcnow() - pressed).total_seconds()) > 60:
            return
        if new.attributes.get("event_type") != "read":
            return
        entry = er.async_get(self.hass).async_get(entity_id)
        if (
            entry is None
            or entry.platform != ESPHOME_DOMAIN
            or not matches_object_id(entry.unique_id, INBOX_EVENT_OBJECT_ID)
            or entry.device_id is None
        ):
            return
        self.hass.async_create_task(self.async_read(entry.device_id), "libreecho inbox read")
