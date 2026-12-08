"""Wake-up alarms on every voice device.

An Echo keeps its own alarms (timerd), so they ring with Wi-Fi or Home
Assistant down. Home Assistant sets them through the Echo's ``set_alarm``
action (firmware keys 250-259), reads them back from its "Alarms" sensor, and
reacts to its "Alarm" event. Each alarm Home Assistant sets carries a short
tag; the rest of what Home Assistant knows about it (whose it is, its label,
what music it plays, lights, make-sure-I'm-up, skip days off) is kept here
under that tag. The Echo stays the source of truth: an alarm removed on the
Echo is forgotten here too.

Any other Assist satellite (Voice PE, older Echo firmware) gets alarms that
Home Assistant runs: a countdown here, then the device plays a ring (or its
music) until stopped, snoozed, or 5 minutes pass.

Skipping works the same for both: "skip tomorrow", days off (Workday
integration or a days-off calendar) and away pause (nobody it belongs to is
home). An Echo alarm that should not ring is taken off the Echo shortly before
it is due and put back once that time has passed.

Every alarm fires ``libreecho_alarm`` events (``soon`` before it rings, then
``ringing``, ``snoozed``, ``stopped``, ``missed``) for automations and the
get-ready blueprint.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, time, timedelta
import logging
import re
import secrets
import string
from typing import Any, Final

from homeassistant.const import STATE_HOME, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .adapters import DeviceAdapter, EchoAdapter, async_get_adapter, async_get_voice_devices
from .const import DOMAIN, STATIC_URL
from .devices import ESPHOME_DOMAIN, _entity_id

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY: Final = f"{DOMAIN}.alarms"
STORAGE_VERSION: Final = 1
SAVE_DELAY: Final = 2
EVENT_ALARM: Final = "libreecho_alarm"
SIGNAL_ALARMS: Final = f"{DOMAIN}_alarms_changed"

SOUNDS: Final = ("auto", "beep", "music")
LIGHTS: Final = ("off", "sunrise", "blink")
KINDS: Final = ("alarm", "nap", "calendar")
DAY_NAMES: Final = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
LABEL_MAX: Final = 48
MEDIA_MAX: Final = 200
PROMPT_MAX: Final = 1000
TAG_RE = re.compile(r"^[a-z0-9]{6}$")
ALPHABET = string.ascii_lowercase + string.digits

# Echo object ids (LibreEcho-UI src/adapter/esphomed_alarm.inc).
LIST_OBJECT_ID: Final = "alarms"
EVENT_OBJECT_ID: Final = "alarm"
SNOOZE_OBJECT_ID: Final = "snooze_alarm"
STOP_OBJECT_ID: Final = "stop_alarms_and_timers"  # key 405, found by its name
SNOOZE_LENGTH_OBJECT_ID: Final = "snooze_length"
ECHO_STATES: Final = {"p": "pending", "r": "ringing", "z": "snoozed"}
ECHO_SOUNDS: Final = {"a": "auto", "b": "beep", "m": "music"}

# Seconds per real second for the alarms Home Assistant runs; tests shrink it.
SCALE = 1.0
TICK: Final = timedelta(seconds=30)
# An Echo alarm that should not ring is taken off this long before it is due.
SKIP_AHEAD: Final = timedelta(minutes=20)
# A just-set alarm may take this long to show up in the Echo's list.
SETTLE: Final = timedelta(seconds=60)
RING_SECONDS: Final = 300
RING_EVERY: Final = 20
SNOOZE_DEFAULT: Final = 9
MUSIC_WAIT: Final = 8.0
GET_READY_DEFAULT: Final = 30
SUNRISE_DEFAULT: Final = 15
LATE_RING: Final = timedelta(minutes=5)
# Calendar alarms: looked up this often, this far ahead, at most this many per rule.
CALENDAR_EVERY: Final = timedelta(minutes=15)
CALENDAR_AHEAD: Final = timedelta(hours=48)
CALENDAR_MAX: Final = 4

DEFAULT_PROMPT: Final = (
    "Give {name} a short, friendly good-morning briefing to hear right after their alarm: "
    "the time, today's weather, what is on their calendar today, and any reminders waiting "
    "for them. Two or three sentences, nothing more."
)


@dataclass
class Alarm:
    """One alarm and what Home Assistant knows about it."""

    tag: str
    device_id: str
    hour: int
    minute: int
    days: list[int] = field(default_factory=list)  # weekdays, 0 is Monday; empty: once
    at: str | None = None  # one-off: the instant it rings (ISO, UTC)
    label: str = ""
    sound: str = "auto"
    media: str = ""
    owner: str | None = None
    kind: str = "alarm"
    lights: str = "off"
    make_sure_up: bool = False
    briefing: bool | None = None  # None: the owner's own choice
    skip_days_off: bool = False
    skip_date: str | None = None  # a local date skipped once ("skip tomorrow")
    suspended: str | None = None  # Echo only: taken off for the occurrence at this ISO time
    rule: str | None = None  # the calendar rule that made it
    created: str = field(default_factory=lambda: dt_util.utcnow().isoformat())
    last_rang: str | None = None  # Home Assistant-run: the local date it last rang

    @property
    def repeats(self) -> bool:
        return bool(self.days)


@dataclass
class EchoAlarm:
    """One entry of an Echo's Alarms sensor."""

    id: int
    hour: int
    minute: int
    days: list[int]
    sound: str
    state: str
    tag: str


def new_tag(taken: set[str]) -> str:
    while True:
        tag = "".join(secrets.choice(ALPHABET) for _ in range(6))
        if tag not in taken:
            return tag


def echo_days(days: list[int]) -> int:
    """Weekdays (0 Monday) as the Echo's mask (bit 0 Sunday)."""
    mask = 0
    for day in days:
        mask |= 1 << ((day + 1) % 7)
    return mask


def days_from_echo(mask: int) -> list[int]:
    return sorted((bit - 1) % 7 for bit in range(7) if mask & (1 << bit))


def parse_days(text: str | None) -> list[int]:
    """"weekdays", "weekends", "every day", "mon wed fri", "monday and friday"."""
    text = (text or "").casefold().strip()
    if not text or text in ("once", "one time", "tomorrow", "today"):
        return []
    if text in ("every day", "everyday", "daily", "all", "each day"):
        return list(range(7))
    if text in ("weekdays", "week days", "workdays", "work days", "mon-fri", "monday to friday"):
        return [0, 1, 2, 3, 4]
    if text in ("weekends", "weekend", "sat-sun"):
        return [5, 6]
    days = set()
    for word in re.findall(r"[a-z]+", text):
        for index, name in enumerate(DAY_NAMES):
            if word.startswith(name) or (name == "thu" and word.startswith("thur")):
                days.add(index)
    if not days:
        raise HomeAssistantError(f"I don't know which days '{text}' means")
    return sorted(days)


def parse_echo_list(text: str | None) -> list[EchoAlarm] | None:
    """The Echo's Alarms sensor: ``id:HHMM:hexdays:a|b|m:p|r|z:tag`` with ";" between.

    None when the sensor has no value yet (unknown or unavailable).
    """
    if text is None or text in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    alarms = []
    for item in text.split(";"):
        parts = item.split(":")
        if len(parts) != 6 or not parts[0].isdigit() or len(parts[1]) != 4 or not parts[1].isdigit():
            continue
        try:
            mask = int(parts[2], 16)
        except ValueError:
            continue
        alarms.append(EchoAlarm(
            int(parts[0]), int(parts[1][:2]), int(parts[1][2:]), days_from_echo(mask),
            ECHO_SOUNDS.get(parts[3], "auto"), ECHO_STATES.get(parts[4], "pending"), parts[5],
        ))
    return alarms


def spoken_time(hour: int, minute: int) -> str:
    suffix = "AM" if hour < 12 else "PM"
    twelve = hour % 12 or 12
    return f"{twelve}:{minute:02d} {suffix}" if minute else f"{twelve} {suffix}"


def spoken_days(days: list[int]) -> str:
    if not days:
        return ""
    if days == list(range(7)):
        return "every day"
    if days == [0, 1, 2, 3, 4]:
        return "on weekdays"
    if days == [5, 6]:
        return "on weekends"
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    picked = [names[d] + "s" for d in days]
    return "on " + (", ".join(picked[:-1]) + " and " + picked[-1] if len(picked) > 1 else picked[0])


class Alarms:
    """Every alarm in the house, on Echos and on other voice devices."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.alarms: dict[str, Alarm] = {}
        self.options: dict[str, Any] = {
            "away_pause": True,
            "workday_entity": None,
            "days_off_calendar": None,
            "missed_alert": True,
            "get_ready_minutes": GET_READY_DEFAULT,
        }
        self.people: dict[str, dict[str, Any]] = {}
        self.rules: dict[str, dict[str, Any]] = {}
        self._calendar_at: datetime | None = None
        self._unsubs: list[CALLBACK_TYPE] = []
        self._set_at: dict[str, datetime] = {}
        self._soon_sent: set[str] = set()
        self._ringing: dict[str, set[str]] = {}  # device id -> tags ringing or snoozed
        self._rings: dict[str, _Ring] = {}  # device id -> Home Assistant-run ring
        self._music: dict[str, str] = {}  # device id -> MA player started for an alarm
        self._watched: set[str] = set()
        self._lock = asyncio.Lock()
        self.ring_url: str | None = None
        self._days_off: dict[str, bool] = {}

    # -- storage ----------------------------------------------------------

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        names = {f.name for f in fields(Alarm)}
        for raw in data.get("alarms", []):
            try:
                alarm = Alarm(**{k: v for k, v in raw.items() if k in names})
            except TypeError:
                continue
            self.alarms[alarm.tag] = alarm
        self.options.update({k: v for k, v in data.get("options", {}).items() if k in self.options})
        self.people = data.get("people", {})
        self.rules = data.get("rules", {})

    def _raw(self) -> dict[str, Any]:
        return {
            "alarms": [asdict(a) for a in self.alarms.values()],
            "options": self.options,
            "people": self.people,
            "rules": self.rules,
        }

    @callback
    def save(self) -> None:
        self._store.async_delay_save(self._raw, SAVE_DELAY)
        async_dispatcher_send(self.hass, SIGNAL_ALARMS)

    async def async_flush(self) -> None:
        await self._store.async_save(self._raw())

    # -- start / stop -----------------------------------------------------

    @callback
    def async_start(self) -> None:
        self._unsubs.append(async_track_time_interval(self.hass, self._tick, TICK))
        self._watch()
        self.hass.async_create_task(self.async_tick(), "libreecho alarms")

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._watched.clear()
        for ring in self._rings.values():
            ring.cancel()
        self._rings.clear()

    @callback
    def _watch(self) -> None:
        """Follow each Echo's Alarms sensor and Alarm event."""
        entities = []
        for adapter in async_get_voice_devices(self.hass):
            if not self.on_echo(adapter):
                continue
            ents = er.async_entries_for_device(er.async_get(self.hass), adapter.device_id)
            for domain, object_id in (("sensor", LIST_OBJECT_ID), ("event", EVENT_OBJECT_ID)):
                entity_id = _entity_id(ents, domain, object_id)
                if entity_id and entity_id not in self._watched:
                    entities.append(entity_id)
        if entities:
            self._watched.update(entities)
            self._unsubs.append(async_track_state_change_event(self.hass, entities, self._changed))

    async def _tick(self, _now: datetime) -> None:
        await self.async_tick()

    # -- devices ----------------------------------------------------------

    def on_echo(self, adapter: DeviceAdapter | None) -> bool:
        """The device keeps its own alarms (Echo firmware with set_alarm)."""
        return (
            isinstance(adapter, EchoAdapter)
            and adapter.node is not None
            and self.hass.services.has_service(ESPHOME_DOMAIN, f"{adapter.node}_set_alarm")
        )

    def _echo_entity(self, device_id: str, domain: str, object_id: str) -> str | None:
        return _entity_id(er.async_entries_for_device(er.async_get(self.hass), device_id), domain, object_id)

    def echo_list(self, device_id: str) -> list[EchoAlarm] | None:
        entity_id = self._echo_entity(device_id, "sensor", LIST_OBJECT_ID)
        state = self.hass.states.get(entity_id) if entity_id else None
        return parse_echo_list(state.state if state else None)

    # -- times ------------------------------------------------------------

    def next_due(self, alarm: Alarm, now: datetime | None = None, *, honour_skips: bool = True) -> datetime | None:
        """When it next rings (local time), or None when it won't."""
        now = dt_util.as_local(now or dt_util.utcnow())
        if alarm.at:
            at = dt_util.parse_datetime(alarm.at)
            if at is None:
                return None
            at = dt_util.as_local(at)
            if at < now - timedelta(minutes=1):
                return None
            if honour_skips and self.skip_reason(alarm, at.date()):
                return None
            return at
        if not alarm.days:
            return None
        today = now.date()
        for ahead in range(15):
            day = today + timedelta(days=ahead)
            if day.weekday() not in alarm.days:
                continue
            when = datetime.combine(day, time(alarm.hour, alarm.minute), tzinfo=dt_util.get_default_time_zone())
            if when <= now:
                continue
            if honour_skips and self.skip_reason(alarm, day):
                continue
            return when
        return None

    def _skip_sync(self, alarm: Alarm, day: date) -> str | None:
        """Skips known without asking anyone: skip once, and the cached days off."""
        if alarm.skip_date == day.isoformat():
            return "skipped"
        if alarm.skip_days_off and self._days_off.get(day.isoformat()):
            return "day off"
        return None

    def skip_reason(self, alarm: Alarm, day: date) -> str | None:
        """Why the occurrence on this local date won't ring, or None."""
        if reason := self._skip_sync(alarm, day):
            return reason
        if alarm.kind != "nap" and self.options.get("away_pause") and self._away(alarm):
            return "away"
        return None

    async def async_check_days_off(self, days: list[date]) -> None:
        """Fill the days-off cache from the Workday sensor and the days-off calendar."""
        cache: dict[str, bool] = {}
        workday = self.options.get("workday_entity")
        calendar = self.options.get("days_off_calendar")
        for day in days:
            off = False
            if workday and self.hass.services.has_service("workday", "check_date"):
                try:
                    reply = await self.hass.services.async_call(
                        "workday", "check_date", {"entity_id": workday, "check_date": day},
                        blocking=True, return_response=True,
                    )
                    off = not (reply or {}).get(workday, {}).get("workday", True)
                except HomeAssistantError as err:
                    _LOGGER.debug("Workday check failed: %s", err)
            if not off and calendar and self.hass.services.has_service("calendar", "get_events"):
                start = dt_util.start_of_local_day(day)
                try:
                    reply = await self.hass.services.async_call(
                        "calendar", "get_events",
                        {"entity_id": calendar, "start_date_time": start, "end_date_time": start + timedelta(days=1)},
                        blocking=True, return_response=True,
                    )
                    events = (reply or {}).get(calendar, {}).get("events", [])
                    off = any("T" not in str(e.get("start", "")) for e in events)
                except HomeAssistantError as err:
                    _LOGGER.debug("Days-off calendar check failed: %s", err)
            cache[day.isoformat()] = off
        self._days_off = cache

    def _away(self, alarm: Alarm) -> bool:
        """Nobody the alarm is for is home (its owner, else everyone)."""
        people = self.hass.data.get(DOMAIN, {}).get("people")
        if alarm.owner and people is not None and (person := people.person(alarm.owner)) and person.person_entity_id:
            state = self.hass.states.get(person.person_entity_id)
            return state is not None and state.state not in (STATE_HOME, STATE_UNKNOWN, STATE_UNAVAILABLE)
        states = self.hass.states.async_all("person")
        known = [s for s in states if s.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)]
        return bool(known) and all(s.state != STATE_HOME for s in known)

    # -- what the pages and the assistant see ------------------------------

    def person_name(self, person_id: str | None) -> str | None:
        people = self.hass.data.get(DOMAIN, {}).get("people")
        person = people.person(person_id) if people is not None and person_id else None
        return person.name if person else None

    def listing(self) -> list[dict[str, Any]]:
        """Every alarm: Home Assistant's own, and ones set on an Echo itself."""
        rows = []
        now = dt_util.utcnow()
        for adapter in async_get_voice_devices(self.hass):
            on_echo = self.on_echo(adapter)
            echo = {a.tag: a for a in (self.echo_list(adapter.device_id) or [])} if on_echo else {}
            for alarm in self.alarms.values():
                if alarm.device_id != adapter.device_id:
                    continue
                state = echo[alarm.tag].state if alarm.tag in echo else ("ringing" if alarm.device_id in self._rings and self._rings[alarm.device_id].tag == alarm.tag else "pending")
                rows.append(self._row(alarm, adapter, state, now))
            for tag, entry in echo.items():
                if tag in self.alarms:
                    continue
                rows.append({
                    "tag": "", "echo_id": entry.id, "device_id": adapter.device_id, "device": adapter.name,
                    "area": adapter.area_name, "hour": entry.hour, "minute": entry.minute, "days": entry.days,
                    "label": "", "sound": entry.sound, "owner": None, "owner_name": None, "kind": "alarm",
                    "state": entry.state, "next": None, "skip": None, "on_echo": True, "lights": "off",
                    "make_sure_up": False, "briefing": None, "skip_days_off": False, "media": "",
                })
        rows.sort(key=lambda r: (r["next"] or "9999", r["hour"], r["minute"]))
        return rows

    def _row(self, alarm: Alarm, adapter: DeviceAdapter, state: str, now: datetime) -> dict[str, Any]:
        due = self.next_due(alarm, now)
        nominal = self.next_due(alarm, now, honour_skips=False)
        skip = None
        if nominal is not None and (due is None or due != nominal):
            skip = self.skip_reason(alarm, nominal.date()) or "skipped"
        return {
            **{k: v for k, v in asdict(alarm).items() if k not in ("suspended", "created", "last_rang")},
            "device": adapter.name, "area": adapter.area_name, "owner_name": self.person_name(alarm.owner),
            "state": state, "next": due.isoformat() if due else None, "skip": skip,
            "on_echo": self.on_echo(adapter),
        }

    # -- setting and cancelling -------------------------------------------

    async def async_set(
        self,
        device_id: str,
        *,
        hour: int | None = None,
        minute: int | None = None,
        days: list[int] | None = None,
        at: datetime | None = None,
        label: str = "",
        sound: str = "auto",
        media: str = "",
        owner: str | None = None,
        kind: str = "alarm",
        lights: str = "off",
        make_sure_up: bool = False,
        briefing: bool | None = None,
        skip_days_off: bool = False,
        rule: str | None = None,
    ) -> Alarm:
        """Add an alarm to a voice device."""
        adapter = async_get_adapter(self.hass, device_id)
        if adapter is None:
            raise HomeAssistantError("That is not a voice device")
        if sound not in SOUNDS or lights not in LIGHTS or kind not in KINDS:
            raise HomeAssistantError("Unknown alarm sound, lights or kind")
        label = " ".join((label or "").split())[:LABEL_MAX]
        if any(c in label for c in "\"\\;:"):
            label = re.sub(r"[\"\\;:]", "", label)
        days = sorted(set(days or []))
        if any(not 0 <= d <= 6 for d in days):
            raise HomeAssistantError("Days are 0 (Monday) to 6 (Sunday)")
        if at is None:
            if hour is None or minute is None or not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise HomeAssistantError("An alarm needs a time")
            if not days:
                now = dt_util.now()
                at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if at <= now:
                    at += timedelta(days=1)
        else:
            if days:
                raise HomeAssistantError("A repeating alarm has a time of day, not a date")
            at = dt_util.as_local(at).replace(microsecond=0)
            if at <= dt_util.now():
                raise HomeAssistantError("That time has already passed")
            hour, minute = at.hour, at.minute
        alarm = Alarm(
            tag=new_tag(set(self.alarms)), device_id=device_id, hour=hour, minute=minute, days=days,
            at=dt_util.as_utc(at).isoformat() if at else None, label=label, sound=sound,
            media=(media or "")[:MEDIA_MAX], owner=owner, kind=kind, lights=lights,
            make_sure_up=make_sure_up, briefing=briefing, skip_days_off=skip_days_off, rule=rule,
        )
        if self.on_echo(adapter):
            await self._echo_add(adapter, alarm)
        self.alarms[alarm.tag] = alarm
        self.save()
        return alarm

    async def _echo_add(self, adapter: EchoAdapter, alarm: Alarm) -> None:
        epoch = 0
        if alarm.at and (at := dt_util.parse_datetime(alarm.at)):
            epoch = int(at.timestamp())
        await self.hass.services.async_call(
            ESPHOME_DOMAIN, f"{adapter.node}_set_alarm",
            {
                "epoch": epoch, "hour": alarm.hour, "minute": alarm.minute, "days": echo_days(alarm.days),
                "sound": alarm.sound, "tag": alarm.tag, "label": alarm.label,
            },
            blocking=True,
        )
        self._set_at[alarm.tag] = dt_util.utcnow()

    async def _echo_cancel(self, adapter: EchoAdapter, echo_id: int) -> None:
        await self.hass.services.async_call(
            ESPHOME_DOMAIN, f"{adapter.node}_cancel_alarm", {"id": echo_id}, blocking=True
        )

    async def async_update(self, tag: str, **changes: Any) -> Alarm:
        """Change an alarm. A new time or days replaces it on the device."""
        alarm = self._get(tag)
        timing = {k: changes.pop(k) for k in ("hour", "minute", "days", "sound", "label", "device_id") if k in changes}
        for key, value in changes.items():
            if key not in ("media", "owner", "lights", "make_sure_up", "briefing", "skip_days_off"):
                raise HomeAssistantError(f"{key} can't be changed")
            if key == "lights" and value not in LIGHTS:
                raise HomeAssistantError("Lights are off, sunrise or blink")
            setattr(alarm, key, value)
        if timing and any(getattr(alarm, k) != v for k, v in timing.items()):
            spec = asdict(alarm)
            spec.update(timing)
            await self.async_cancel(tag)
            new = await self.async_set(
                spec["device_id"], hour=spec["hour"], minute=spec["minute"], days=spec["days"],
                label=spec["label"], sound=spec["sound"], media=spec["media"], owner=spec["owner"],
                kind=spec["kind"], lights=spec["lights"], make_sure_up=spec["make_sure_up"],
                briefing=spec["briefing"], skip_days_off=spec["skip_days_off"], rule=spec["rule"],
            )
            return new
        self.save()
        return alarm

    def _get(self, tag: str) -> Alarm:
        if (alarm := self.alarms.get(tag)) is None:
            raise HomeAssistantError("That alarm was not found")
        return alarm

    async def async_cancel(self, tag: str | None = None, *, device_id: str | None = None, echo_id: int | None = None) -> None:
        """Delete an alarm (by tag, or an Echo's own alarm by its id)."""
        if tag:
            alarm = self._get(tag)
            adapter = async_get_adapter(self.hass, alarm.device_id)
            if self.on_echo(adapter):
                entry = next((a for a in self.echo_list(alarm.device_id) or [] if a.tag == tag), None)
                if entry is not None:
                    await self._echo_cancel(adapter, entry.id)
            if (ring := self._rings.get(alarm.device_id)) and ring.tag == tag:
                ring.cancel()
                self._rings.pop(alarm.device_id, None)
            self.alarms.pop(tag, None)
            self._set_at.pop(tag, None)
            self.save()
            return
        adapter = async_get_adapter(self.hass, device_id)
        if not self.on_echo(adapter) or echo_id is None:
            raise HomeAssistantError("That alarm was not found")
        await self._echo_cancel(adapter, echo_id)

    async def async_skip(self, tag: str, skip: bool = True) -> datetime | None:
        """Skip (or un-skip) the next time this alarm would ring; returns that time."""
        alarm = self._get(tag)
        if not alarm.repeats:
            if skip:
                await self.async_cancel(tag)
            return None
        if not skip:
            alarm.skip_date = None
            self.save()
            await self.async_tick()
            return self.next_due(alarm)
        due = self.next_due(alarm)
        if due is None:
            raise HomeAssistantError("That alarm is not going to ring")
        alarm.skip_date = due.date().isoformat()
        self.save()
        await self.async_tick()
        return due

    # -- the regular check -------------------------------------------------

    async def async_tick(self, now: datetime | None = None) -> None:
        """Keep Echo alarms in step, run the others, and send "soon"."""
        async with self._lock:
            now = now or dt_util.utcnow()
            local = dt_util.as_local(now)
            if any(a.skip_days_off for a in self.alarms.values()):
                await self.async_check_days_off([local.date() + timedelta(days=i) for i in range(8)])
            self._watch()
            if self.rules and (self._calendar_at is None or now - self._calendar_at >= CALENDAR_EVERY):
                self._calendar_at = now
                await self._calendar_alarms(now)
            changed = False
            for alarm in list(self.alarms.values()):
                adapter = async_get_adapter(self.hass, alarm.device_id)
                if adapter is None:
                    continue
                try:
                    if self.on_echo(adapter):
                        changed |= await self._keep_echo(adapter, alarm, now)
                    else:
                        changed |= await self._run_here(adapter, alarm, now)
                except HomeAssistantError as err:
                    _LOGGER.warning("Alarm %s on %s: %s", alarm.tag, adapter.name, err)
                self._get_ready(adapter, alarm, now)
            if changed:
                self.save()

    async def _keep_echo(self, adapter: EchoAdapter, alarm: Alarm, now: datetime) -> bool:
        listed = self.echo_list(adapter.device_id)
        if listed is None:
            return False  # the Echo is offline or has not reported yet
        entry = next((a for a in listed if a.tag == alarm.tag), None)
        if alarm.suspended:
            due = dt_util.parse_datetime(alarm.suspended)
            if due is None or now > due + timedelta(minutes=1):
                alarm.suspended = None
                if alarm.skip_date and due and dt_util.as_local(due).date().isoformat() == alarm.skip_date:
                    alarm.skip_date = None
                if entry is None:
                    if alarm.repeats:
                        await self._echo_add(adapter, alarm)
                    else:
                        self.alarms.pop(alarm.tag, None)
                return True
            return False
        if entry is None:
            # Not on the Echo: just set and not listed yet, or gone (rang
            # once, or deleted on the Echo itself).
            if now - self._set_at.get(alarm.tag, datetime.min.replace(tzinfo=now.tzinfo)) < SETTLE:
                return False
            self.alarms.pop(alarm.tag, None)
            self._set_at.pop(alarm.tag, None)
            return True
        if entry.state != "pending":
            return False
        nominal = self.next_due(alarm, now, honour_skips=False)
        if nominal is None or nominal - dt_util.as_local(now) > SKIP_AHEAD:
            return False
        if reason := self.skip_reason(alarm, nominal.date()):
            _LOGGER.info("Holding %s's alarm at %s (%s)", adapter.name, nominal, reason)
            await self._echo_cancel(adapter, entry.id)
            alarm.suspended = dt_util.as_utc(nominal).isoformat()
            return True
        return False

    async def _run_here(self, adapter: DeviceAdapter, alarm: Alarm, now: datetime) -> bool:
        """Home Assistant runs this one: ring when due."""
        local = dt_util.as_local(now)
        # Looking back a few minutes: a late check still rings it, a little late.
        nominal = self.next_due(alarm, now - LATE_RING, honour_skips=False)
        if nominal is None:
            if not alarm.repeats:
                self.alarms.pop(alarm.tag, None)
                return True
            return False
        if nominal > local:
            return False
        day = nominal.date().isoformat()
        if alarm.last_rang == day and alarm.repeats:
            return False
        alarm.last_rang = day
        reason = self.skip_reason(alarm, nominal.date())
        if alarm.skip_date == day:
            alarm.skip_date = None
        if reason:
            _LOGGER.info("Not ringing %s's alarm at %s (%s)", adapter.name, nominal, reason)
        else:
            self._start_ring(adapter, alarm)
        if not alarm.repeats:
            self.alarms.pop(alarm.tag, None)
        return True

    def sunrise_minutes(self, device_id: str) -> int:
        """The sunrise lead the device uses (household setting, or its own)."""
        settings = self.hass.data.get(DOMAIN, {}).get("settings")
        value = None
        if settings is not None:
            try:
                value = settings.wanted(device_id, "sunrise_alarm_lead")
            except (KeyError, AttributeError):
                value = None
        try:
            minutes = int(float(value)) if value is not None else SUNRISE_DEFAULT
        except (TypeError, ValueError):
            minutes = SUNRISE_DEFAULT
        return minutes if minutes > 0 else SUNRISE_DEFAULT

    def _get_ready(self, adapter: DeviceAdapter, alarm: Alarm, now: datetime) -> None:
        """Send "soon" (get-ready lead) and start a sunrise (sunrise lead)."""
        if alarm.kind == "nap":
            return
        due = self.next_due(alarm, now)
        if due is None:
            return
        left = due - dt_util.as_local(now)
        leads = [("soon", int(self.options.get("get_ready_minutes") or 0))]
        if alarm.lights == "sunrise":
            leads.append(("sunrise", self.sunrise_minutes(adapter.device_id)))
        for kind, lead in leads:
            key = f"{kind}:{alarm.tag}@{due.isoformat()}"
            if lead > 0 and timedelta(0) < left <= timedelta(minutes=lead) and key not in self._soon_sent:
                self._soon_sent.add(key)
                self.fire(kind, adapter, alarm, minutes=round(left.total_seconds() / 60))

    # -- calendar alarms ---------------------------------------------------------

    def rules_listing(self) -> list[dict[str, Any]]:
        return [
            {**rule, "owner_name": self.person_name(rule.get("owner"))}
            for rule in sorted(self.rules.values(), key=lambda r: r["calendar"])
        ]

    async def async_save_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        """Add or change a rule: an alarm some minutes before (or after) matching events."""
        if not self.hass.states.get(rule["calendar"]) or not rule["calendar"].startswith("calendar."):
            raise HomeAssistantError("Choose a calendar")
        if async_get_adapter(self.hass, rule["device_id"]) is None:
            raise HomeAssistantError("Choose a voice device")
        rule_id = rule.pop("rule_id", None) or new_tag(set(self.rules))
        rule["rule_id"] = rule_id
        rule["words"] = " ".join(rule.get("words", "").split())
        old = self.rules.get(rule_id)
        self.rules[rule_id] = rule
        self.save()
        if old is not None:
            for alarm in [a for a in self.alarms.values() if a.rule == rule_id]:
                await self.async_cancel(alarm.tag)
        self._calendar_at = None
        await self.async_tick()
        return rule

    async def async_delete_rule(self, rule_id: str) -> None:
        self.rules.pop(rule_id, None)
        for alarm in [a for a in self.alarms.values() if a.rule == rule_id]:
            await self.async_cancel(alarm.tag)
        self.save()

    @staticmethod
    def rule_matches(rule: dict[str, Any], title: str) -> bool:
        words = [w for w in re.split(r"[,\s]+", rule.get("words", "").casefold()) if w]
        title = (title or "").casefold()
        return all(w in title for w in words)

    async def _calendar_alarms(self, now: datetime) -> None:
        """Keep one-off alarms in step with the next 48 hours of each rule's calendar.

        They are ordinary alarms on the device, so an Echo still rings if Home
        Assistant is down; an event that moves moves its alarm.
        """
        if not self.hass.services.has_service("calendar", "get_events"):
            return
        for rule in list(self.rules.values()):
            rule_id = rule["rule_id"]
            current = {a.at: a for a in self.alarms.values() if a.rule == rule_id and a.at}
            wanted: dict[str, str] = {}
            if rule.get("enabled", True):
                try:
                    reply = await self.hass.services.async_call(
                        "calendar", "get_events",
                        {"entity_id": rule["calendar"], "start_date_time": now,
                         "end_date_time": now + CALENDAR_AHEAD + timedelta(minutes=max(0, rule["offset_minutes"]))},
                        blocking=True, return_response=True,
                    )
                except HomeAssistantError as err:
                    _LOGGER.warning("Calendar alarms: %s could not be read: %s", rule["calendar"], err)
                    continue
                for event in (reply or {}).get(rule["calendar"], {}).get("events", []):
                    start = dt_util.parse_datetime(str(event.get("start", "")))
                    if start is None or not self.rule_matches(rule, event.get("summary", "")):
                        continue
                    at = dt_util.as_utc(start) - timedelta(minutes=rule["offset_minutes"])
                    if now < at <= now + CALENDAR_AHEAD and len(wanted) < CALENDAR_MAX:
                        wanted[at.isoformat()] = (event.get("summary") or "")[:LABEL_MAX]
            for at_iso, alarm in current.items():
                if at_iso not in wanted:
                    try:
                        await self.async_cancel(alarm.tag)
                    except HomeAssistantError as err:
                        _LOGGER.warning("Calendar alarm %s could not be removed: %s", alarm.tag, err)
            for at_iso, label in wanted.items():
                if at_iso in current:
                    continue
                try:
                    await self.async_set(
                        rule["device_id"], at=dt_util.parse_datetime(at_iso), label=label, kind="calendar",
                        sound=rule.get("sound", "auto"), owner=rule.get("owner"),
                        lights=rule.get("lights", "off"), make_sure_up=bool(rule.get("make_sure_up")), rule=rule_id,
                    )
                except HomeAssistantError as err:
                    _LOGGER.warning("Calendar alarm for %s could not be set: %s", label, err)

    # -- events --------------------------------------------------------------

    @callback
    def fire(self, kind: str, adapter: DeviceAdapter, alarm: Alarm | None, **extra: Any) -> None:
        people = self.hass.data.get(DOMAIN, {}).get("people")
        person = people.person(alarm.owner) if people is not None and alarm and alarm.owner else None
        self.hass.bus.async_fire(EVENT_ALARM, {
            "type": kind,
            "device_id": adapter.device_id,
            "device": adapter.name,
            "area_id": adapter.area_id,
            "tag": alarm.tag if alarm else None,
            "label": alarm.label if alarm else "",
            "kind": alarm.kind if alarm else "alarm",
            "person_id": alarm.owner if alarm else None,
            "person": person.name if person else None,
            "person_entity_id": person.person_entity_id if person else None,
            "time": f"{alarm.hour:02d}:{alarm.minute:02d}" if alarm else None,
            **extra,
        })
        listeners = self.hass.data.get(DOMAIN, {}).get("alarm_listeners", [])
        for listener in list(listeners):
            listener(kind, adapter, alarm)

    @callback
    def _changed(self, event: Event) -> None:
        entity_id = event.data["entity_id"]
        new = event.data.get("new_state")
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None or entry.device_id is None or new is None:
            return
        adapter = async_get_adapter(self.hass, entry.device_id)
        if adapter is None:
            return
        if entry.domain == "sensor":
            listed = parse_echo_list(new.state) or []
            now_ringing = {a.tag for a in listed if a.state in ("ringing", "snoozed") and a.tag}
            if now_ringing:
                self._ringing[adapter.device_id] = now_ringing | self._ringing.get(adapter.device_id, set())
            async_dispatcher_send(self.hass, SIGNAL_ALARMS)
            return
        kind = new.attributes.get("event_type")
        if kind not in ("ringing", "snoozed", "stopped", "missed"):
            return
        old = event.data.get("old_state")
        if old is not None and old.state == new.state:
            return
        self.hass.async_create_task(self._echo_event(adapter, kind), "libreecho alarm event")

    async def _echo_event(self, adapter: EchoAdapter, kind: str) -> None:
        # The list and the event come from the same poll on the Echo; give the
        # list a moment to arrive.
        await asyncio.sleep(0.3 * SCALE)
        listed = self.echo_list(adapter.device_id) or []
        if kind == "ringing":
            tags = [a.tag for a in listed if a.state == "ringing"]
            self._ringing[adapter.device_id] = set(tags)
        else:
            tags = sorted(self._ringing.get(adapter.device_id, set()))
            if kind in ("stopped", "missed"):
                still = {a.tag for a in listed if a.state in ("ringing", "snoozed")}
                self._ringing[adapter.device_id] = still
        alarm = next((self.alarms[t] for t in tags if t in self.alarms), None)
        if kind == "ringing" and alarm is not None and alarm.sound == "music":
            await self._start_music(adapter, alarm)
        elif kind in ("snoozed", "stopped", "missed"):
            await self._stop_music(adapter)
        if kind == "missed":
            await self._missed(adapter, alarm)
        self.fire(kind, adapter, alarm)

    # -- music -----------------------------------------------------------------

    def media_for(self, alarm: Alarm) -> str:
        return alarm.media or (self.people.get(alarm.owner or "", {}).get("media") or "")

    async def _start_music(self, adapter: DeviceAdapter, alarm: Alarm) -> bool:
        """Start the alarm's music; tell an Echo whether it plays."""
        from .media import ma_player_for  # noqa: PLC0415

        media = self.media_for(alarm)
        player = ma_player_for(self.hass, adapter.device_id) if media else None
        playing = False
        if player and self.hass.services.has_service("music_assistant", "play_media"):
            try:
                await self.hass.services.async_call(
                    "music_assistant", "play_media",
                    {"entity_id": player, "media_id": media, "enqueue": "replace"},
                    blocking=True,
                )
                end = asyncio.get_running_loop().time() + MUSIC_WAIT * SCALE
                while asyncio.get_running_loop().time() < end:
                    state = self.hass.states.get(player)
                    if state is not None and state.state == "playing":
                        playing = True
                        break
                    await asyncio.sleep(0.25 * SCALE)
            except HomeAssistantError as err:
                _LOGGER.warning("Alarm music on %s could not start: %s", adapter.name, err)
        if playing:
            self._music[adapter.device_id] = player
        if isinstance(adapter, EchoAdapter) and adapter.node and self.hass.services.has_service(
            ESPHOME_DOMAIN, f"{adapter.node}_alarm_music"
        ):
            await self.hass.services.async_call(
                ESPHOME_DOMAIN, f"{adapter.node}_alarm_music", {"playing": playing}, blocking=True
            )
        return playing

    async def _stop_music(self, adapter: DeviceAdapter) -> None:
        player = self._music.pop(adapter.device_id, None)
        if player and self.hass.services.has_service("media_player", "media_pause"):
            try:
                await self.hass.services.async_call(
                    "media_player", "media_pause", {"entity_id": player}, blocking=True
                )
            except HomeAssistantError as err:
                _LOGGER.debug("Could not pause %s: %s", player, err)

    # -- missed ------------------------------------------------------------------

    async def _missed(self, adapter: DeviceAdapter, alarm: Alarm | None) -> None:
        if not self.options.get("missed_alert"):
            return
        when = spoken_time(alarm.hour, alarm.minute) if alarm else "An"
        where = adapter.area_name or adapter.name
        text = f"Your {when} alarm in the {where} rang out and nobody stopped it."
        if alarm is None:
            text = f"An alarm in the {where} rang out and nobody stopped it."
        target = self.people.get(alarm.owner or "", {}).get("notify") if alarm else None
        try:
            if target and self.hass.services.has_service("notify", target.removeprefix("notify.")):
                await self.hass.services.async_call(
                    "notify", target.removeprefix("notify."),
                    {"title": "Missed alarm", "message": text}, blocking=True,
                )
            else:
                await self.hass.services.async_call(
                    "persistent_notification", "create",
                    {"title": "Missed alarm", "message": text, "notification_id": f"libreecho_missed_{adapter.device_id}"},
                    blocking=True,
                )
        except HomeAssistantError as err:
            _LOGGER.warning("Missed alarm alert failed: %s", err)

    # -- ringing on devices Home Assistant runs ------------------------------------

    def ringing_here(self, device_id: str) -> bool:
        if device_id in self._rings:
            return True
        return any(a.state == "ringing" for a in self.echo_list(device_id) or [])

    @callback
    def _start_ring(self, adapter: DeviceAdapter, alarm: Alarm, *, snoozed: bool = False) -> None:
        if (old := self._rings.pop(adapter.device_id, None)) is not None:
            old.cancel()
        ring = _Ring(self, adapter, alarm)
        self._rings[adapter.device_id] = ring
        ring.start()

    async def async_snooze(self, device_id: str, minutes: int | None = None) -> int:
        """Snooze what rings on a device; returns the minutes."""
        adapter = async_get_adapter(self.hass, device_id)
        if adapter is None:
            raise HomeAssistantError("That is not a voice device")
        if self.on_echo(adapter):
            button = self._echo_entity(device_id, "button", SNOOZE_OBJECT_ID)
            if button is None:
                raise HomeAssistantError(f"{adapter.name} has no snooze button")
            await self.hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
            number = self._echo_entity(device_id, "number", SNOOZE_LENGTH_OBJECT_ID)
            state = self.hass.states.get(number) if number else None
            try:
                return int(float(state.state)) if state else SNOOZE_DEFAULT
            except ValueError:
                return SNOOZE_DEFAULT
        ring = self._rings.get(device_id)
        if ring is None:
            raise HomeAssistantError("No alarm is ringing there")
        minutes = minutes or SNOOZE_DEFAULT
        ring.snooze(minutes)
        return minutes

    async def async_stop_ringing(self, device_id: str) -> bool:
        adapter = async_get_adapter(self.hass, device_id)
        if adapter is None:
            return False
        if self.on_echo(adapter):
            button = self._echo_entity(device_id, "button", STOP_OBJECT_ID)
            if button is None:
                return False
            await self.hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
            return True
        ring = self._rings.pop(device_id, None)
        if ring is None:
            return False
        ring.stop("stopped")
        return True

    def ring_sound_url(self) -> str | None:
        if self.ring_url:
            return self.ring_url
        try:
            return get_url(self.hass, prefer_external=False) + f"{STATIC_URL}/alarm.wav"
        except NoURLAvailableError:
            return None


class _Ring:
    """An alarm ringing on a device Home Assistant runs."""

    def __init__(self, alarms: Alarms, adapter: DeviceAdapter, alarm: Alarm) -> None:
        self.alarms = alarms
        self.adapter = adapter
        self.alarm = alarm
        self.tag = alarm.tag
        self.task: asyncio.Task | None = None
        self.snoozed_until: float | None = None

    def start(self) -> None:
        self.task = self.alarms.hass.async_create_background_task(self._run(), "libreecho alarm ring")

    def cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()

    def snooze(self, minutes: int) -> None:
        self.cancel()
        self.alarms.hass.async_create_task(self.alarms._stop_music(self.adapter))
        self.alarms.fire("snoozed", self.adapter, self.alarm, minutes=minutes)
        self.task = self.alarms.hass.async_create_background_task(
            self._run(delay=minutes * 60 * SCALE), "libreecho alarm snooze"
        )

    def stop(self, kind: str) -> None:
        self.cancel()
        self.alarms.hass.async_create_task(self.alarms._stop_music(self.adapter))
        self.alarms.fire(kind, self.adapter, self.alarm)

    async def _run(self, delay: float = 0.0) -> None:
        if delay:
            await asyncio.sleep(delay)
        self.alarms.fire("ringing", self.adapter, self.alarm)
        music = False
        if self.alarm.sound == "music":
            music = await self.alarms._start_music(self.adapter, self.alarm)
        loop = asyncio.get_running_loop()
        end = loop.time() + RING_SECONDS * SCALE
        while loop.time() < end:
            if not music:
                try:
                    url = self.alarms.ring_sound_url()
                    if url and self.adapter.can("sound_url"):
                        await self.adapter.async_play_sound(url=url)
                    else:
                        label = f" {self.alarm.label}." if self.alarm.label else ""
                        await self.adapter.async_say(
                            f"It's {spoken_time(self.alarm.hour, self.alarm.minute)}. Time to wake up.{label}"
                        )
                except HomeAssistantError as err:
                    _LOGGER.warning("Alarm on %s could not ring: %s", self.adapter.name, err)
            await asyncio.sleep(RING_EVERY * SCALE)
        if self.alarms._rings.get(self.adapter.device_id) is self:
            self.alarms._rings.pop(self.adapter.device_id, None)
        await self.alarms._stop_music(self.adapter)
        await self.alarms._missed(self.adapter, self.alarm)
        self.alarms.fire("missed", self.adapter, self.alarm)
