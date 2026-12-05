"""Calendar: events become inbox items when they start.

- Each person can have their own calendar (Plugins tab), as reminders (said
  after their next answer, once voice ID recognises them; escalating to a
  glow after 3 hours) or notifications (glow where they were last heard).
- Household calendars (LibreEcho's Configure) become notifications on every
  voice device, or on the devices in the area the event's location names.

Timed events only; all-day events are left out. Events are looked up every
5 minutes and added at their start time.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from ..adapters import async_get_voice_devices
from ..const import CONF_HOUSEHOLD_CALENDARS, DOMAIN
from ..plugins import LibreEchoPlugin, PersonField
from ..reminders import NOTIFICATION, REMINDER

_LOGGER = logging.getLogger(__name__)

POLL = timedelta(minutes=5)
LOOKAHEAD = timedelta(minutes=6)
FIELD_CALENDAR = "calendar"
FIELD_AS = "calendar_as"


class CalendarPlugin(LibreEchoPlugin):
    key = "calendar"
    name = "Calendar"
    description = "Calendar events as reminders or notifications, per person or for the household."
    version = "1.0"
    builtin = True

    def __init__(self) -> None:
        self._unsubs: list[CALLBACK_TYPE] = []
        self._scheduled: dict[str, CALLBACK_TYPE] = {}
        self._done: dict[str, datetime] = {}

    def person_fields(self) -> list[PersonField]:
        return [
            PersonField(FIELD_CALENDAR, "Calendar", "entity", domain="calendar",
                        help="Their own calendar. Its events are for them only."),
            PersonField(FIELD_AS, "Calendar events as", "select", options=[REMINDER, NOTIFICATION],
                        help="reminder: said after their next answer. notification: the ring glows."),
        ]

    async def async_setup(self, api) -> None:
        await super().async_setup(api)
        self._unsubs.append(async_track_time_interval(api.hass, self._poll, POLL))
        api.hass.async_create_task(self._poll(), "libreecho calendar")

    async def async_unload(self) -> None:
        for unsub in [*self._unsubs, *self._scheduled.values()]:
            unsub()
        self._unsubs.clear()
        self._scheduled.clear()

    # -- what to watch --------------------------------------------------------

    def sources(self) -> list[tuple[str, str | None, str]]:
        """(calendar entity, person id or None, kind)."""
        hass: HomeAssistant = self.api.hass
        out: list[tuple[str, str | None, str]] = []
        for person_id, calendar in self.api.people_with(FIELD_CALENDAR).items():
            kind = self.api.person_setting(person_id, FIELD_AS) or REMINDER
            out.append((calendar, person_id, kind if kind in (REMINDER, NOTIFICATION) else REMINDER))
        entries = hass.config_entries.async_entries(DOMAIN)
        for calendar in (entries[0].options.get(CONF_HOUSEHOLD_CALENDARS) or []) if entries else []:
            out.append((calendar, None, NOTIFICATION))
        return out

    # -- polling ----------------------------------------------------------------

    async def _poll(self, _now: Any = None) -> None:
        hass: HomeAssistant = self.api.hass
        now = dt_util.utcnow()
        for key, until in list(self._done.items()):
            if until < now:
                del self._done[key]
        for calendar, person_id, kind in self.sources():
            if hass.states.get(calendar) is None:
                continue
            try:
                response = await hass.services.async_call(
                    "calendar", "get_events",
                    {"entity_id": calendar, "start_date_time": now - timedelta(minutes=1),
                     "end_date_time": now + LOOKAHEAD},
                    blocking=True, return_response=True,
                )
            except HomeAssistantError as err:
                _LOGGER.debug("Could not read %s: %s", calendar, err)
                continue
            for event in (response or {}).get(calendar, {}).get("events", []):
                self._consider(calendar, person_id, kind, event, now)

    @callback
    def _consider(self, calendar: str, person_id: str | None, kind: str, event: dict, now: datetime) -> None:
        start = event.get("start")
        if not isinstance(start, str) or "T" not in start:
            return  # all-day
        when = dt_util.parse_datetime(start)
        if when is None:
            return
        when = dt_util.as_utc(when)
        if when < now - timedelta(minutes=1) or when > now + LOOKAHEAD:
            return
        key = f"{calendar}|{event.get('uid') or event.get('summary')}|{start}"
        if key in self._scheduled or key in self._done:
            return

        @callback
        def due(_when: datetime) -> None:
            self._scheduled.pop(key, None)
            self._done[key] = dt_util.utcnow() + timedelta(hours=1)
            self._add(person_id, kind, event, key)

        if when <= now:
            due(now)
        else:
            self._scheduled[key] = async_track_point_in_utc_time(self.api.hass, due, when)

    @callback
    def _add(self, person_id: str | None, kind: str, event: dict, key: str) -> None:
        hass: HomeAssistant = self.api.hass
        inbox = hass.data[DOMAIN]["inbox"]
        summary = (event.get("summary") or "Calendar event").strip()
        device_ids: list[str] = []
        if kind == NOTIFICATION:
            if person_id is not None:
                nearest = self.api.people.nearest_device(person_id)
                device_ids = [nearest] if nearest else []
            elif location := (event.get("location") or "").strip():
                device_ids = self._area_devices(location)
        inbox.notify(summary, person_id=person_id, kind=kind, source="calendar",
                     device_ids=device_ids, key=key)

    def _area_devices(self, location: str) -> list[str]:
        hass = self.api.hass
        wanted = location.casefold()
        areas = [a for a in ar.async_get(hass).async_list_areas()
                 if a.name.casefold() == wanted or wanted.startswith(a.name.casefold())]
        if not areas:
            return []
        ids = {a.id for a in areas}
        return [d.device_id for d in async_get_voice_devices(hass) if d.area_id in ids]
