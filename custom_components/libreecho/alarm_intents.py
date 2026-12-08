"""Alarm intents: set, list, cancel or skip, snooze and stop, by voice.

Offered to LLM agents as tools (llm.py). The alarm goes on the device that
heard the request unless a room is named, and belongs to whoever voice ID
says is speaking.
"""

from __future__ import annotations

from datetime import timedelta
import re

import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import intent
from homeassistant.util import dt as dt_util

from .adapters import DeviceAdapter, async_get_adapter, async_get_voice_devices
from .alarms import Alarm, Alarms, parse_days, spoken_days, spoken_time
from .const import DOMAIN

INTENT_SET_ALARM = "LibreEchoSetAlarm"
INTENT_LIST_ALARMS = "LibreEchoListAlarms"
INTENT_CANCEL_ALARM = "LibreEchoCancelAlarm"
INTENT_SNOOZE_ALARM = "LibreEchoSnoozeAlarm"
INTENT_STOP_ALARM = "LibreEchoStopAlarm"
ALARM_INTENTS = (
    INTENT_SET_ALARM, INTENT_LIST_ALARMS, INTENT_CANCEL_ALARM, INTENT_SNOOZE_ALARM, INTENT_STOP_ALARM,
)
NAP_MAX_MINUTES = 12 * 60

TIME_RE = re.compile(r"^\s*(\d{1,2})(?:[:.h ]?(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\s*$", re.I)


def parse_time(text: str) -> tuple[int, int]:
    """"7", "7:30", "07:30", "7.30 pm", "730am", "19:05", "noon", "midnight"."""
    text = (text or "").strip().casefold()
    if text in ("noon", "midday"):
        return 12, 0
    if text == "midnight":
        return 0, 0
    match = TIME_RE.match(text)
    if not match:
        raise HomeAssistantError(f"I don't understand the time '{text}'")
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if (suffix := (match.group(3) or "").replace(".", "")):
        if not 1 <= hour <= 12:
            raise HomeAssistantError(f"I don't understand the time '{text}'")
        hour = hour % 12 + (12 if suffix == "pm" else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise HomeAssistantError(f"I don't understand the time '{text}'")
    return hour, minute


def _alarms(intent_obj: intent.Intent) -> Alarms:
    alarms = intent_obj.hass.data.get(DOMAIN, {}).get("alarms")
    if alarms is None:
        raise intent.IntentHandleError("Alarms are not set up")
    return alarms


def _speaker(intent_obj: intent.Intent) -> str | None:
    people = intent_obj.hass.data.get(DOMAIN, {}).get("people")
    turn = people.current(intent_obj.device_id) if people is not None else None
    return turn.person.id if turn is not None and turn.household else None


def _device(intent_obj: intent.Intent, room: str | None) -> DeviceAdapter:
    hass = intent_obj.hass
    if room:
        wanted = room.casefold().strip()
        for area in ar.async_get(hass).async_list_areas():
            if area.name.casefold() == wanted or wanted in [a.casefold() for a in area.aliases]:
                for adapter in async_get_voice_devices(hass):
                    if adapter.area_id == area.id:
                        return adapter
        for adapter in async_get_voice_devices(hass):
            if adapter.name.casefold() == wanted:
                return adapter
        raise intent.IntentHandleError(f"There's no voice device in {room}")
    adapter = async_get_adapter(hass, intent_obj.device_id)
    if adapter is None:
        raise intent.IntentHandleError("Say which room the alarm is for")
    return adapter


def describe(alarm: Alarm) -> str:
    text = spoken_time(alarm.hour, alarm.minute)
    if alarm.days:
        text += " " + spoken_days(alarm.days)
    elif alarm.at and (at := dt_util.parse_datetime(alarm.at)):
        day = dt_util.as_local(at).date()
        today = dt_util.now().date()
        if day == today + timedelta(days=1):
            text += " tomorrow"
        elif day != today:
            text += " on " + dt_util.as_local(at).strftime("%A")
    if alarm.label:
        text += f" ({alarm.label})"
    return text


class SetAlarmIntent(intent.IntentHandler):
    """Set a wake-up alarm, or a nap."""

    intent_type = INTENT_SET_ALARM
    description = (
        "Set a wake-up alarm on this device (or in a named room). Give time as HH:MM in 24-hour "
        "time ('07:30'), or in_minutes for a nap or 'wake me in 20 minutes'. days repeats it: "
        "'weekdays', 'weekends', 'every day' or day names ('mon wed fri'); leave it out for a "
        "one-time alarm. sound 'music' wakes with music (music says what to play, e.g. a "
        "playlist name); 'beep' is the plain ring. Not for kitchen timers or reminders."
    )
    slot_schema = {
        vol.Optional("time"): str,
        vol.Optional("in_minutes"): vol.All(vol.Coerce(int), vol.Range(1, NAP_MAX_MINUTES)),
        vol.Optional("days"): str,
        vol.Optional("label"): str,
        vol.Optional("sound"): vol.In(("beep", "music", "auto")),
        vol.Optional("music"): str,
        vol.Optional("room"): str,
    }

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        value = {k: v["value"] for k, v in slots.items()}
        alarms = _alarms(intent_obj)
        adapter = _device(intent_obj, value.get("room"))
        owner = _speaker(intent_obj)
        try:
            if "in_minutes" in value:
                at = dt_util.now() + timedelta(minutes=value["in_minutes"])
                alarm = await alarms.async_set(
                    adapter.device_id, at=at, label=value.get("label") or "Nap", kind="nap",
                    sound=value.get("sound", "auto"), media=value.get("music", ""), owner=owner,
                )
            elif "time" in value:
                hour, minute = parse_time(value["time"])
                sound = value.get("sound") or ("music" if value.get("music") else "auto")
                defaults = alarms.people.get(owner or "", {})
                alarm = await alarms.async_set(
                    adapter.device_id, hour=hour, minute=minute, days=parse_days(value.get("days")),
                    label=value.get("label", ""), sound=sound, media=value.get("music", ""), owner=owner,
                    lights=defaults.get("lights", "off"), make_sure_up=bool(defaults.get("make_sure_up")),
                    skip_days_off=bool(defaults.get("skip_days_off")),
                )
            else:
                raise intent.IntentHandleError("Say what time the alarm is for")
        except HomeAssistantError as err:
            raise intent.IntentHandleError(str(err)) from err
        response = intent_obj.create_response()
        if alarm.kind == "nap":
            response.async_set_speech(
                f"OK, I'll wake you in {value['in_minutes']} minute{'s' if value['in_minutes'] != 1 else ''}."
            )
        else:
            where = "" if adapter.device_id == intent_obj.device_id else f" in the {adapter.area_name or adapter.name}"
            response.async_set_speech(f"Alarm set for {describe(alarm)}{where}.")
        return response


class ListAlarmsIntent(intent.IntentHandler):
    """Say which alarms are set."""

    intent_type = INTENT_LIST_ALARMS
    description = (
        "List the alarms that are set (on this device, in a named room, or 'all' rooms), with "
        "when each next rings and whose it is. Use before cancelling or skipping when unsure which."
    )
    slot_schema = {vol.Optional("room"): str}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        room = slots.get("room", {}).get("value")
        alarms = _alarms(intent_obj)
        rows = alarms.listing()
        if room and room.casefold() not in ("all", "everywhere", "house", "the house"):
            device = _device(intent_obj, room).device_id
            rows = [r for r in rows if r["device_id"] == device]
        elif not room and intent_obj.device_id:
            here = [r for r in rows if r["device_id"] == intent_obj.device_id]
            rows = here or rows
        response = intent_obj.create_response()
        if not rows:
            response.async_set_speech("There are no alarms set.")
            return response
        parts = []
        for row in rows:
            text = spoken_time(row["hour"], row["minute"])
            if row["days"]:
                text += " " + spoken_days(row["days"])
            if row["label"]:
                text += f" ({row['label']})"
            if row["owner_name"]:
                text += f" for {row['owner_name']}"
            if row["skip"]:
                text += f", skipped next time ({row['skip']})"
            if row["device_id"] != intent_obj.device_id:
                text += f" in the {row['area'] or row['device']}"
            parts.append(text)
        response.async_set_speech(
            f"There {'is' if len(parts) == 1 else 'are'} {len(parts)} alarm{'s' if len(parts) > 1 else ''}: "
            + "; ".join(parts) + "."
        )
        response.async_set_speech_slots({"alarms": rows})
        return response


class CancelAlarmIntent(intent.IntentHandler):
    """Cancel an alarm, or skip its next ring."""

    intent_type = INTENT_CANCEL_ALARM
    description = (
        "Cancel an alarm, or with skip_next skip only its next ring ('skip tomorrow's alarm', "
        "'no alarm tomorrow'). Name it by time (HH:MM, 24-hour) or label; with neither, the "
        "speaker's (or this room's) only alarm. all cancels every alarm in this room."
    )
    slot_schema = {
        vol.Optional("time"): str,
        vol.Optional("label"): str,
        vol.Optional("skip_next"): vol.Coerce(bool),
        vol.Optional("all"): vol.Coerce(bool),
        vol.Optional("room"): str,
    }

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        value = {k: v["value"] for k, v in slots.items()}
        alarms = _alarms(intent_obj)
        owner = _speaker(intent_obj)
        if value.get("room"):
            devices = {_device(intent_obj, value["room"]).device_id}
        else:
            devices = {intent_obj.device_id}
        candidates = [a for a in alarms.alarms.values()]
        if value.get("time"):
            hour, minute = parse_time(value["time"])
            candidates = [a for a in candidates if (a.hour, a.minute) == (hour, minute)]
        if value.get("label"):
            wanted = value["label"].casefold()
            candidates = [a for a in candidates if wanted in a.label.casefold()]
        if not value.get("time") and not value.get("label") or value.get("all"):
            mine = [a for a in candidates if owner and a.owner == owner]
            candidates = mine or [a for a in candidates if a.device_id in devices]
        elif len(candidates) > 1:
            narrowed = [a for a in candidates if a.device_id in devices] or [
                a for a in candidates if owner and a.owner == owner
            ]
            candidates = narrowed or candidates
        response = intent_obj.create_response()
        if not candidates:
            response.async_set_speech("I couldn't find that alarm.")
            return response
        if len(candidates) > 1 and not value.get("all"):
            listed = "; ".join(describe(a) for a in candidates)
            response.async_set_speech(f"Which one? There are {len(candidates)}: {listed}.")
            return response
        try:
            if value.get("skip_next"):
                said = []
                for alarm in candidates:
                    due = await alarms.async_skip(alarm.tag)
                    said.append(
                        f"{spoken_time(alarm.hour, alarm.minute)} on {due.strftime('%A')}" if due else describe(alarm)
                    )
                response.async_set_speech(f"OK, I'll skip the {', '.join(said)} alarm. It rings as usual after that.")
                return response
            for alarm in candidates:
                await alarms.async_cancel(alarm.tag)
        except HomeAssistantError as err:
            raise intent.IntentHandleError(str(err)) from err
        if len(candidates) == 1:
            response.async_set_speech(f"Cancelled the {describe(candidates[0])} alarm.")
        else:
            response.async_set_speech(f"Cancelled {len(candidates)} alarms.")
        return response


class SnoozeAlarmIntent(intent.IntentHandler):
    """Snooze the alarm ringing here."""

    intent_type = INTENT_SNOOZE_ALARM
    description = "Snooze the alarm ringing on this device. minutes is optional."
    slot_schema = {vol.Optional("minutes"): vol.All(vol.Coerce(int), vol.Range(1, 60))}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        alarms = _alarms(intent_obj)
        response = intent_obj.create_response()
        if not intent_obj.device_id or not alarms.ringing_here(intent_obj.device_id):
            response.async_set_speech("No alarm is ringing here.")
            return response
        try:
            minutes = await alarms.async_snooze(intent_obj.device_id, slots.get("minutes", {}).get("value"))
        except HomeAssistantError as err:
            raise intent.IntentHandleError(str(err)) from err
        response.async_set_speech(f"Snoozed for {minutes} minutes.")
        return response


class StopAlarmIntent(intent.IntentHandler):
    """Stop the alarm ringing here."""

    intent_type = INTENT_STOP_ALARM
    description = "Stop the alarm ringing on this device (the alarm stays set for next time)."

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        alarms = _alarms(intent_obj)
        response = intent_obj.create_response()
        stopped = bool(intent_obj.device_id) and await alarms.async_stop_ringing(intent_obj.device_id)
        response.async_set_speech("Alarm stopped." if stopped else "No alarm is ringing here.")
        return response


ALL_HANDLERS = (SetAlarmIntent, ListAlarmsIntent, CancelAlarmIntent, SnoozeAlarmIntent, StopAlarmIntent)
