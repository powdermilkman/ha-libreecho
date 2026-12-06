"""No music visuals for audiobooks.

The Echo's light ring dances to music. For an audiobook or a podcast that is
just a distraction, so while an Echo's Music Assistant player is playing one
the Echo is told (ESPHome action ``set_spoken_audio``) and its ring stays on
its resting look. Music brings the visuals back.

Music Assistant's Home Assistant player reports ``media_content_type`` "music"
even for a book, so the content id is what tells: ``library://audiobook/290``,
``<provider>://podcast_episode/...`` and so on.

Each Echo has a "Music visuals off for audiobooks" switch, on by default. An
Echo forgets the hold when it loses Home Assistant, so it is sent again when the
Echo comes back.
"""

from __future__ import annotations

import asyncio
import logging
import re

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .devices import ESPHOME_DOMAIN, echo_devices
from .media import ma_player_for

_LOGGER = logging.getLogger(__name__)

ACTION = "set_spoken_audio"
PLAYING = {"playing", "buffering"}
SPOKEN_TYPES = {"audiobook", "podcast", "episode", "podcast_episode"}
SPOKEN_ID = re.compile(r"://(audiobook|podcast|podcast_episode)/", re.IGNORECASE)


def is_spoken(state: State | None) -> bool:
    """Whether a media player is playing an audiobook or a podcast."""
    if state is None or state.state not in PLAYING:
        return False
    kind = str(state.attributes.get("media_content_type") or "").casefold()
    if kind in SPOKEN_TYPES:
        return True
    return bool(SPOKEN_ID.search(str(state.attributes.get("media_content_id") or "")))


class SpokenAudio:
    """Tells each Echo when its Music Assistant player is reading to someone."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.enabled: dict[str, bool] = {}  # device id -> switch; missing is on
        self._sent: dict[str, bool] = {}
        self._lock = asyncio.Lock()
        self._unsub = None

    @callback
    def async_start(self) -> None:
        self._unsub = self.hass.bus.async_listen("state_changed", self._state_changed)
        self.async_schedule()

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def async_set_enabled(self, device_id: str, on: bool) -> None:
        self.enabled[device_id] = on
        self.async_schedule()

    @callback
    def async_schedule(self) -> None:
        self.hass.async_create_task(self.async_refresh(), "libreecho spoken audio")

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if entity_id.startswith("media_player."):
            if new is None or old is None or is_spoken(new) != is_spoken(old) or new.state != old.state:
                self.async_schedule()
            return
        # An Echo back online has dropped its hold: send it again.
        if (
            old is not None
            and new is not None
            and old.state == STATE_UNAVAILABLE
            and new.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
        ):
            entry = er.async_get(self.hass).async_get(entity_id)
            if entry is not None and entry.platform == ESPHOME_DOMAIN and entry.device_id in self._sent:
                self._sent.pop(entry.device_id, None)
                self.async_schedule()

    async def async_refresh(self) -> None:
        async with self._lock:
            for device in echo_devices(self.hass):
                await self._update(device.id)

    async def _update(self, device_id: str) -> None:
        service = self._service(device_id)
        if service is None:
            return
        player = ma_player_for(self.hass, device_id)
        want = (
            self.enabled.get(device_id, True)
            and player is not None
            and is_spoken(self.hass.states.get(player))
        )
        if self._sent.get(device_id) is want:
            return
        try:
            await self.hass.services.async_call(
                ESPHOME_DOMAIN, service, {"active": want}, blocking=True
            )
        except HomeAssistantError as err:
            _LOGGER.debug("Could not tell %s about spoken audio: %s", device_id, err)
            return
        self._sent[device_id] = want

    def _service(self, device_id: str) -> str | None:
        """The Echo's set_spoken_audio action, if its firmware has one."""
        from .adapters import EchoAdapter, async_get_adapter

        adapter = async_get_adapter(self.hass, device_id)
        if not isinstance(adapter, EchoAdapter) or not adapter.node:
            return None
        service = f"{adapter.node}_{ACTION}"
        return service if self.hass.services.has_service(ESPHOME_DOMAIN, service) else None

