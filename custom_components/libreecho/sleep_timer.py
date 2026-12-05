"""Sleep timer: "stop the audiobook in 30 minutes", on any voice device.

On an Echo whose firmware has the ``sleep_timer`` action (LibreEcho-UI keys
185-188) the countdown and the fade run on the Echo: the volume steps down
smoothly, the ring dims, and playback pauses through Music Assistant so the
book keeps its place. The minutes left come from the Echo's own "Sleep timer"
sensor.

Anywhere else (Home Assistant Voice PE, other Assist satellites, older Echo
firmware) Home Assistant runs it: a countdown, then the media player's volume
stepped down every few seconds over the fade, a pause (or stop), and the old
volume put back once playback has stopped. The player is the device's own
when it plays, else one playing in the same area.

Either way, a ``libreecho_sleep_timer`` event fires with ``finished`` or
``cancelled`` for timers Home Assistant runs; Echos fire their own "Sleep
timer ended" event entity.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Final

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES, STATE_PLAYING
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .adapters import SLEEP_TIMER, DeviceAdapter, EchoAdapter
from .devices import ESPHOME_DOMAIN, _entity_id

_LOGGER = logging.getLogger(__name__)

DEFAULT_FADE_SECONDS: Final = 120
MINUTES_MAX: Final = 720
FADE_MAX_SECONDS: Final = 600
SIGNAL_SLEEP: Final = "libreecho_sleep_{}"
EVENT_SLEEP: Final = "libreecho_sleep_timer"
SENSOR_OBJECT_ID: Final = "sleep_timer"

# Seconds per real second; tests shrink it. Fade steps and the hold limit are
# in the same scaled seconds.
SCALE = 1.0
STEP_SECONDS: Final = 5
HOLD_SECONDS: Final = 20


@dataclass
class _Timer:
    """A timer Home Assistant runs for one device."""

    device_id: str
    player: str
    minutes: int
    fade: int
    started: float
    task: asyncio.Task | None = None
    start_volume: float | None = None
    fading: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def seconds_left(self, now: float) -> float:
        return max(0.0, self.started + self.minutes * 60 * SCALE - now)


def _check(minutes: int, fade_seconds: int) -> None:
    if not 1 <= minutes <= MINUTES_MAX:
        raise HomeAssistantError(f"A sleep timer is 1 to {MINUTES_MAX} minutes")
    if not 0 <= fade_seconds <= FADE_MAX_SECONDS:
        raise HomeAssistantError(f"The fade is 0 to {FADE_MAX_SECONDS} seconds")


class SleepTimers:
    """The sleep timers of every voice device."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._timers: dict[str, _Timer] = {}

    # -- which way --------------------------------------------------------

    @staticmethod
    def on_device(adapter: DeviceAdapter) -> bool:
        """The Echo runs it itself."""
        return isinstance(adapter, EchoAdapter) and adapter.can(SLEEP_TIMER)

    def echo_sensor(self, device_id: str) -> str | None:
        """The Echo's "Sleep timer" sensor (minutes left)."""
        entities = er.async_entries_for_device(er.async_get(self.hass), device_id)
        return _entity_id(entities, "sensor", SENSOR_OBJECT_ID)

    def player_for(self, adapter: DeviceAdapter) -> str | None:
        """The player to fade: the device's own if it plays, else one playing in its area."""
        own = getattr(adapter, "media_player", None)
        if own and (state := self.hass.states.get(own)) and state.state == STATE_PLAYING:
            return own
        if adapter.area_id:
            ents = er.async_get(self.hass)
            devs = dr.async_get(self.hass)
            for state in self.hass.states.async_all("media_player"):
                if state.state != STATE_PLAYING:
                    continue
                entry = ents.async_get(state.entity_id)
                if entry is None:
                    continue
                area = entry.area_id
                if area is None and entry.device_id and (dev := devs.async_get(entry.device_id)):
                    area = dev.area_id
                if area == adapter.area_id:
                    return state.entity_id
        return own

    # -- state ------------------------------------------------------------

    @callback
    def minutes_left(self, adapter: DeviceAdapter) -> int:
        """Whole minutes until the pause, 0 when off."""
        timer = self._timers.get(adapter.device_id)
        if timer is not None:
            left = timer.seconds_left(self.hass.loop.time())
            return int(-(-left // (60 * SCALE))) if left > 0 else 0
        if self.on_device(adapter) and (sensor := self.echo_sensor(adapter.device_id)):
            state = self.hass.states.get(sensor)
            try:
                return max(0, int(float(state.state))) if state else 0
            except ValueError:
                return 0
        return 0

    # -- start and cancel -------------------------------------------------

    async def async_start(
        self, adapter: DeviceAdapter, minutes: int, fade_seconds: int = DEFAULT_FADE_SECONDS
    ) -> None:
        """Start or change the timer on one device."""
        _check(minutes, fade_seconds)
        if self.on_device(adapter):
            await self._async_cancel_local(adapter.device_id, fire=False)
            await self.hass.services.async_call(
                ESPHOME_DOMAIN,
                f"{adapter.node}_sleep_timer",
                {"minutes": minutes, "fade_seconds": fade_seconds},
                blocking=True,
            )
            self._changed(adapter.device_id)
            return
        player = self.player_for(adapter)
        if player is None:
            raise HomeAssistantError(f"{adapter.name} has no media player to stop")
        await self._async_cancel_local(adapter.device_id, fire=False)
        timer = _Timer(adapter.device_id, player, minutes, fade_seconds, self.hass.loop.time())
        timer.task = self.hass.async_create_background_task(
            self._async_run(timer), f"libreecho sleep timer {adapter.name}"
        )
        self._timers[adapter.device_id] = timer
        self._changed(adapter.device_id)

    async def async_cancel(self, adapter: DeviceAdapter) -> bool:
        """Stop the timer; True if one was running."""
        if self.on_device(adapter):
            running = self.minutes_left(adapter) > 0
            await self.hass.services.async_call(
                ESPHOME_DOMAIN, f"{adapter.node}_sleep_timer_cancel", {}, blocking=True
            )
            self._changed(adapter.device_id)
            return running
        return await self._async_cancel_local(adapter.device_id, fire=True)

    async def _async_cancel_local(self, device_id: str, *, fire: bool) -> bool:
        timer = self._timers.pop(device_id, None)
        if timer is None:
            return False
        if timer.task is not None and not timer.task.done():
            timer.task.cancel()
            await asyncio.gather(timer.task, return_exceptions=True)
        if timer.fading and timer.start_volume is not None:
            await self._set_volume(timer.player, timer.start_volume)
        if fire:
            self.hass.bus.async_fire(EVENT_SLEEP, {"device_id": device_id, "type": "cancelled"})
        self._changed(device_id)
        return True

    async def async_stop(self) -> None:
        """Unload: cancel every timer Home Assistant runs, putting volumes back."""
        for device_id in list(self._timers):
            await self._async_cancel_local(device_id, fire=False)

    # -- the timer Home Assistant runs ------------------------------------

    async def _async_run(self, timer: _Timer) -> None:
        loop = self.hass.loop
        fade = timer.fade * SCALE
        end = timer.started + timer.minutes * 60 * SCALE
        minute = 60 * SCALE
        # Count down, waking each minute so the number shows the minutes left.
        while (wait := end - fade - loop.time()) > 0:
            await asyncio.sleep(min(wait, minute))
            self._changed(timer.device_id)
        state = self.hass.states.get(timer.player)
        volume = state.attributes.get("volume_level") if state else None
        if fade > 0 and isinstance(volume, (int, float)):
            timer.start_volume = float(volume)
            timer.fading = True
            while (left := end - loop.time()) > 0:
                share = left / fade
                await self._set_volume(timer.player, round(timer.start_volume * share * share, 3))
                await asyncio.sleep(min(left, STEP_SECONDS * SCALE))
            await self._set_volume(timer.player, 0.0)
        else:
            await asyncio.sleep(max(0.0, end - loop.time()))
        await self._pause(timer.player)
        if timer.fading:
            # Hold at 0 until playback has stopped, so the tail of the book is
            # not heard at the old volume, then put the volume back.
            hold_end = loop.time() + HOLD_SECONDS * SCALE
            while loop.time() < hold_end:
                state = self.hass.states.get(timer.player)
                if state is None or state.state != STATE_PLAYING:
                    break
                await asyncio.sleep(0.5 * SCALE)
            timer.fading = False
            await self._set_volume(timer.player, timer.start_volume or 0.0)
        if self._timers.get(timer.device_id) is timer:
            del self._timers[timer.device_id]
        self.hass.bus.async_fire(EVENT_SLEEP, {"device_id": timer.device_id, "type": "finished"})
        _LOGGER.debug("Sleep timer finished on %s", timer.player)
        self._changed(timer.device_id)

    async def _set_volume(self, player: str, volume: float) -> None:
        try:
            await self.hass.services.async_call(
                "media_player",
                "volume_set",
                {ATTR_ENTITY_ID: player, "volume_level": max(0.0, min(1.0, volume))},
                blocking=True,
            )
        except HomeAssistantError as err:
            _LOGGER.debug("Sleep timer could not set %s's volume: %s", player, err)

    async def _pause(self, player: str) -> None:
        state = self.hass.states.get(player)
        features = int(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0)) if state else 0
        service = "media_pause" if features & MediaPlayerEntityFeature.PAUSE else "media_stop"
        try:
            await self.hass.services.async_call(
                "media_player", service, {ATTR_ENTITY_ID: player}, blocking=True
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Sleep timer could not stop %s: %s", player, err)

    @callback
    def _changed(self, device_id: str) -> None:
        async_dispatcher_send(self.hass, SIGNAL_SLEEP.format(device_id))
