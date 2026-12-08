"""The wake-up routine around an alarm: room lights, briefing, make sure I'm up.

- **Room lights** (per alarm): *Sunrise* brightens the lights in the alarm's
  area from a warm glow to full over the minutes before it rings; *Blink*
  flashes them while it rings (for an office, or a mid-day alarm).
- **Good-morning briefing**: once the alarm is stopped, the assistant speaks a
  short briefing on that device. The prompt has a default and each person can
  write their own. Off unless the alarm or its owner turns it on.
- **Make sure I'm up**: after the alarm is stopped, watch for signs of life for
  a while: the owner's tracked device (a room sensor, such as Bermuda's area
  sensor) leaving the room, or motion in another area. With none, it rings
  again, on the voice device in the room the owner is now in when that is
  known ("re-ring where you are"), up to a set number of times.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any, Final

from homeassistant.components import conversation
from homeassistant.const import STATE_ON
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util

from .adapters import DeviceAdapter, async_get_voice_devices
from .alarms import DEFAULT_PROMPT, Alarm, Alarms
from .const import DOMAIN
from .models import VOICE, async_ask, model_for

_LOGGER = logging.getLogger(__name__)

SUNRISE_STEPS: Final = 30
SUNRISE_KELVIN: Final = (2000, 4000)
BLINK_SECONDS: Final = 60
BLINK_EVERY: Final = 3
WATCH_MINUTES_DEFAULT: Final = 10
RERINGS_DEFAULT: Final = 2
RERING_DELAY: Final = 15  # seconds from now that a re-ring on an Echo is set for
BRIEFING_MAX: Final = 600
MOTION_CLASSES: Final = ("motion", "occupancy", "presence")

# Seconds per real second; tests shrink it.
SCALE = 1.0


def area_lights(hass: HomeAssistant, area_id: str | None) -> list[str]:
    """The lights in an area (by the entity's own area, else its device's)."""
    if not area_id:
        return []
    ents = er.async_get(hass)
    devs = dr.async_get(hass)
    found = []
    for entry in ents.entities.values():
        if entry.domain != "light" or entry.disabled or entry.hidden:
            continue
        area = entry.area_id
        if area is None and entry.device_id and (device := devs.async_get(entry.device_id)):
            area = device.area_id
        if area == area_id:
            found.append(entry.entity_id)
    return sorted(found)


def _area_of(hass: HomeAssistant, entity_id: str) -> str | None:
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None:
        return None
    if entry.area_id:
        return entry.area_id
    device = dr.async_get(hass).async_get(entry.device_id) if entry.device_id else None
    return device.area_id if device else None


def _area_from_state(hass: HomeAssistant, value: str | None) -> str | None:
    """An area id from a room sensor's state (an area name or id, as Bermuda gives)."""
    if not value:
        return None
    areas = ar.async_get(hass)
    if area := areas.async_get_area(value):
        return area.id
    wanted = value.casefold()
    for area in areas.async_list_areas():
        if area.name.casefold() == wanted or area.id == wanted:
            return area.id
    return None


class WakeRoutine:
    """Reacts to alarm events with lights, the briefing and make sure I'm up."""

    def __init__(self, hass: HomeAssistant, alarms: Alarms) -> None:
        self.hass = hass
        self.alarms = alarms
        self._tasks: dict[str, asyncio.Task] = {}  # "<kind>:<device>" -> task
        self._watches: dict[str, CALLBACK_TYPE] = {}  # tag -> stop watching
        self.rerings: dict[str, int] = {}  # owner (or device) -> re-rings so far this morning

    @callback
    def async_start(self) -> None:
        self.hass.data[DOMAIN].setdefault("alarm_listeners", []).append(self.on_alarm)

    @callback
    def async_stop(self) -> None:
        listeners = self.hass.data.get(DOMAIN, {}).get("alarm_listeners", [])
        if self.on_alarm in listeners:
            listeners.remove(self.on_alarm)
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
        for unsub in self._watches.values():
            unsub()
        self._watches.clear()

    def _run(self, key: str, coro) -> None:
        if (old := self._tasks.pop(key, None)) is not None:
            old.cancel()
        task = self.hass.async_create_background_task(coro, f"libreecho wake {key}")
        self._tasks[key] = task
        task.add_done_callback(lambda t, key=key: self._tasks.pop(key, None) if self._tasks.get(key) is t else None)

    def _stop(self, key: str) -> None:
        if (task := self._tasks.pop(key, None)) is not None:
            task.cancel()

    @callback
    def on_alarm(self, kind: str, adapter: DeviceAdapter, alarm: Alarm | None) -> None:
        if alarm is None:
            return
        device = adapter.device_id
        if kind == "sunrise" and alarm.lights == "sunrise":
            self._run(f"sunrise:{device}", self._sunrise(adapter))
        elif kind == "ringing" and alarm.lights == "blink":
            self._run(f"blink:{device}", self._blink(adapter))
        elif kind in ("snoozed", "stopped", "missed"):
            self._stop(f"blink:{device}")
        if kind == "ringing":
            self._stop_watch(alarm)
        if kind == "stopped":
            self._stop(f"sunrise:{device}")
            if self.briefing_on(alarm):
                self._run(f"briefing:{device}", self.async_briefing(adapter, alarm))
            if self.make_sure_up_on(alarm):
                self._start_watch(adapter, alarm)

    # -- lights --------------------------------------------------------------

    async def _sunrise(self, adapter: DeviceAdapter) -> None:
        lights = area_lights(self.hass, adapter.area_id)
        if not lights:
            return
        minutes = self.alarms.sunrise_minutes(adapter.device_id)
        step_seconds = minutes * 60 / SUNRISE_STEPS * SCALE
        last: dict[str, int] = {}
        for step in range(SUNRISE_STEPS):
            # Someone touched a light: leave the lights alone from now on.
            for light in list(last):
                state = self.hass.states.get(light)
                now_level = state.attributes.get("brightness") if state is not None else None
                if state is None or state.state != STATE_ON or (now_level is not None and abs(now_level - last[light]) > 8):
                    return
            fraction = step / (SUNRISE_STEPS - 1)
            pct = max(1, round(100 * fraction**2))
            kelvin = round(SUNRISE_KELVIN[0] + (SUNRISE_KELVIN[1] - SUNRISE_KELVIN[0]) * fraction)
            for light in lights:
                data: dict[str, Any] = {"entity_id": light, "brightness_pct": pct}
                state = self.hass.states.get(light)
                modes = (state.attributes.get("supported_color_modes") or []) if state else []
                if "color_temp" in modes:
                    data["color_temp_kelvin"] = kelvin
                try:
                    await self.hass.services.async_call("light", "turn_on", data, blocking=True)
                except HomeAssistantError as err:
                    _LOGGER.debug("Sunrise: %s: %s", light, err)
                last[light] = round(pct * 255 / 100)
            await asyncio.sleep(step_seconds)

    async def _blink(self, adapter: DeviceAdapter) -> None:
        lights = area_lights(self.hass, adapter.area_id)
        if not lights:
            return
        loop = asyncio.get_running_loop()
        end = loop.time() + BLINK_SECONDS * SCALE
        while loop.time() < end:
            try:
                await self.hass.services.async_call(
                    "light", "turn_on", {"entity_id": lights, "flash": "short"}, blocking=True
                )
            except HomeAssistantError as err:
                _LOGGER.debug("Blink: %s", err)
            await asyncio.sleep(BLINK_EVERY * SCALE)

    # -- briefing ----------------------------------------------------------------

    def briefing_on(self, alarm: Alarm) -> bool:
        if alarm.briefing is not None:
            return alarm.briefing
        return bool(self.alarms.people.get(alarm.owner or "", {}).get("briefing"))

    def prompt_for(self, alarm: Alarm) -> str:
        prefs = self.alarms.people.get(alarm.owner or "", {})
        name = self.alarms.person_name(alarm.owner) or "the household"
        template = (prefs.get("prompt") or "").strip() or DEFAULT_PROMPT
        now = dt_util.now()
        return (
            template.replace("{name}", name)
            + f"\n\nIt is now {now.strftime('%A %d %B, %H:%M')}."
        )

    async def async_briefing(self, adapter: DeviceAdapter, alarm: Alarm) -> str | None:
        """Ask the voice model for the briefing and say it on the device."""
        prompt = self.prompt_for(alarm)
        model = model_for(self.hass, VOICE)
        try:
            if model is None or model.startswith("ai_task."):
                text = await async_ask(self.hass, VOICE, prompt, task_name="LibreEcho briefing")
            else:
                result = await conversation.async_converse(
                    self.hass, prompt, None, Context(), agent_id=model, device_id=adapter.device_id
                )
                text = result.response.speech.get("plain", {}).get("speech", "")
        except HomeAssistantError as err:
            _LOGGER.warning("Good-morning briefing failed: %s", err)
            return None
        text = " ".join(str(text or "").split())[:BRIEFING_MAX]
        if text:
            try:
                await adapter.async_say(text)
            except HomeAssistantError as err:
                _LOGGER.warning("Briefing could not be spoken on %s: %s", adapter.name, err)
        return text or None

    # -- make sure I'm up ---------------------------------------------------------

    def make_sure_up_on(self, alarm: Alarm) -> bool:
        return alarm.make_sure_up and alarm.kind != "nap"

    def _room_sensor(self, alarm: Alarm) -> str | None:
        return self.alarms.people.get(alarm.owner or "", {}).get("room_sensor")

    def _motion_sensors(self, exclude_area: str | None) -> list[str]:
        found = []
        for state in self.hass.states.async_all("binary_sensor"):
            if state.attributes.get("device_class") not in MOTION_CLASSES:
                continue
            area = _area_of(self.hass, state.entity_id)
            if area and area != exclude_area:
                found.append(state.entity_id)
        return found

    def _key(self, alarm: Alarm) -> str:
        return alarm.owner or alarm.device_id

    @callback
    def _stop_watch(self, alarm: Alarm) -> None:
        if (unsub := self._watches.pop(alarm.tag, None)) is not None:
            unsub()

    @callback
    def _start_watch(self, adapter: DeviceAdapter, alarm: Alarm) -> None:
        """Watch for signs they're up; ring again if there are none."""
        self._stop_watch(alarm)
        room_sensor = self._room_sensor(alarm)
        motion = self._motion_sensors(adapter.area_id)
        minutes = int(self.alarms.options.get("make_sure_up_minutes") or WATCH_MINUTES_DEFAULT)
        unsubs: list[CALLBACK_TYPE] = []

        @callback
        def done() -> None:
            for unsub in unsubs:
                unsub()
            unsubs.clear()
            self._watches.pop(alarm.tag, None)

        @callback
        def up(event: Event) -> None:
            new = event.data.get("new_state")
            if new is None:
                return
            if event.data["entity_id"] == room_sensor:
                area = _area_from_state(self.hass, new.state)
                if area is None or area == adapter.area_id:
                    return
            elif new.state != STATE_ON:
                return
            done()
            self.rerings.pop(self._key(alarm), None)
            self.alarms.fire("up", adapter, alarm)

        @callback
        def timeout(_now) -> None:
            done()
            self.hass.async_create_task(self._rering(adapter, alarm), "libreecho re-ring")

        watched = [e for e in (room_sensor, *motion) if e]
        if watched:
            unsubs.append(async_track_state_change_event(self.hass, watched, up))
        unsubs.append(async_call_later(self.hass, minutes * 60 * SCALE, timeout))
        self._watches[alarm.tag] = done

    def where_now(self, alarm: Alarm, fallback: DeviceAdapter) -> DeviceAdapter:
        """The voice device in the room the owner is in now, else the alarm's own."""
        sensor = self._room_sensor(alarm)
        state = self.hass.states.get(sensor) if sensor else None
        area = _area_from_state(self.hass, state.state if state else None)
        if area and area != fallback.area_id:
            for adapter in async_get_voice_devices(self.hass):
                if adapter.area_id == area:
                    return adapter
        return fallback

    async def _rering(self, adapter: DeviceAdapter, alarm: Alarm) -> None:
        key = self._key(alarm)
        limit = int(self.alarms.options.get("make_sure_up_rerings") or RERINGS_DEFAULT)
        count = self.rerings.get(key, 0)
        if count >= limit:
            self.rerings.pop(key, None)
            return
        self.rerings[key] = count + 1
        target = self.where_now(alarm, adapter)
        self.alarms.fire("not_up", adapter, alarm, rering=count + 1, rering_device_id=target.device_id)
        try:
            await self.alarms.async_set(
                target.device_id, at=dt_util.now() + timedelta(seconds=RERING_DELAY),
                label="Make sure I'm up", sound="beep" if alarm.sound == "beep" else "auto",
                owner=alarm.owner, kind="alarm", lights=alarm.lights, make_sure_up=True,
                briefing=False, media=alarm.media,
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Make sure I'm up: could not ring again: %s", err)
