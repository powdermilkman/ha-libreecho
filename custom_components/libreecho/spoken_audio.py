"""No music visuals for audiobooks.

The Echo's light ring dances to music. For an audiobook or a podcast that is
just a distraction, so while an Echo's Music Assistant player is playing one
the Echo is told (ESPHome action ``set_spoken_audio``) and its ring stays on
its resting look. Music brings the visuals back.

Music Assistant's Home Assistant player reports ``media_content_type`` "music"
even for a book, so the content id is what tells: ``library://audiobook/290``,
``<provider>://podcast_episode/...`` and so on. Other services say it in their
content id, content type, app or source (see SPOKEN_WORDS), and the device's
own media player is checked as well as its Music Assistant player.

Each Echo has a "Music visuals off for audiobooks" switch, on by default. An
Echo forgets the hold when it loses Home Assistant, so it is sent again when the
Echo comes back.

Pausing for a request: ducking is not enough for a narrator, whose voice gets
heard as the end of the request. So when a voice device (an Echo or any Assist
satellite) starts listening while its Music Assistant player reads a book or
a podcast, the player is paused, and played again once the device is idle. It
is left paused if anything else asked that player to do something meanwhile
("pause the book", "play some music", "next chapter"). The same goes for an
announcement spoken through the device's Assist satellite (the inbox read
out, ``libreecho.say``): the satellite goes straight to "responding". Each
voice device has a
"Pause audiobooks while listening" switch, on by default.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque

from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_CALL_SERVICE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .devices import ESPHOME_DOMAIN, echo_devices
from .media import MA, ma_player_for

_LOGGER = logging.getLogger(__name__)

ACTION = "set_spoken_audio"
PLAYING = {"playing", "buffering"}
PAUSED = {"paused", "idle"}
# Words that mark spoken audio in a player's content id, content type, app or
# source, whichever service it came from: Music Assistant ("library://audiobook/",
# "<provider>://podcast_episode/"), Spotify ("spotify:episode:", type "podcast"),
# Cast and Apple TV apps ("Audible", "Podcasts", "Pocket Casts"), feed URLs
# (".../podcast/...mp3"). Titles are not looked at: a song may be called anything.
# "episode" alone is not enough (Home Assistant uses it for TV), except Spotify's.
SPOKEN_WORDS = re.compile(r"audio[ _-]?books?|podcasts?|audible|pocket ?casts|spotify:episode:", re.IGNORECASE)
SPOKEN_FIELDS = ("media_content_id", "media_content_type", "app_name", "app_id", "source")


def is_spoken(state: State | None) -> bool:
    """Whether a media player is playing an audiobook or a podcast."""
    if state is None or state.state not in PLAYING:
        return False
    return any(SPOKEN_WORDS.search(str(state.attributes.get(f) or "")) for f in SPOKEN_FIELDS)


def _content(state: State | None) -> str | None:
    return state.attributes.get("media_content_id") if state is not None else None


def spoken_player(hass: HomeAssistant, device_id: str) -> str | None:
    """The player reading a book or podcast on this voice device, if any.

    Its Music Assistant player, else its own media player (a podcast URL sent
    straight to an Echo, an app casting to a satellite's speaker).
    """
    from .adapters import async_get_adapter

    adapter = async_get_adapter(hass, device_id)
    for player in (ma_player_for(hass, device_id), adapter and adapter.media_player):
        if player and is_spoken(hass.states.get(player)):
            return player
    return None


class SpokenAudio:
    """Tells each Echo when its Music Assistant player is reading to someone."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.enabled: dict[str, bool] = {}  # device id -> switch; missing is on
        self._sent: dict[str, bool] = {}
        self._lock = asyncio.Lock()
        self._unsub: list = []
        self.pause_enabled: dict[str, bool] = {}  # device id -> switch; missing is on
        self._paused: dict[str, str] = {}  # device id -> player paused for its request
        self._paused_item: dict[str, str | None] = {}  # player -> content id it was reading
        self._touched: set[str] = set()  # paused players someone else has since controlled
        # Context ids of our own recent pause and play calls. Kept after the call
        # returns: the bus hands the call event to listeners later.
        self._ours: deque[str] = deque(maxlen=16)

    @callback
    def async_start(self) -> None:
        self._unsub = [
            self.hass.bus.async_listen("state_changed", self._state_changed),
            self.hass.bus.async_listen(EVENT_CALL_SERVICE, self._service_called),
        ]
        self.async_schedule()

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsub:
            unsub()
        self._unsub = []

    @callback
    def async_set_pause_enabled(self, device_id: str, on: bool) -> None:
        self.pause_enabled[device_id] = on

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
        if entity_id.startswith("assist_satellite."):
            self._satellite_changed(entity_id, old, new)
            return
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

    # -- pausing for a request ----------------------------------------------

    @callback
    def _satellite_changed(self, entity_id: str, old: State | None, new: State | None) -> None:
        if old is None or new is None or old.state == new.state:
            return
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None or entry.device_id is None:
            return
        device_id = entry.device_id
        # "responding" alone (no listening first) is an announcement, such as
        # the inbox being read out: the narrator would talk over it too.
        if new.state in ("listening", "responding") and device_id not in self._paused:
            if not self.pause_enabled.get(device_id, True):
                return
            player = spoken_player(self.hass, device_id)
            if player is None:
                return
            self._paused[device_id] = player
            self._paused_item[player] = _content(self.hass.states.get(player))
            self._touched.discard(player)
            self.hass.async_create_task(self._call(player, "media_pause"), "libreecho pause book")
        elif new.state == "idle" and device_id in self._paused:
            player = self._paused.pop(device_id)
            if player in self._touched or player in self._paused.values():
                self._touched.discard(player)
                return
            state = self.hass.states.get(player)
            item = self._paused_item.pop(player, None)
            # Music Assistant's Sendspin player reports "idle", not "paused",
            # after a pause. Either is fine as long as it still holds the same
            # book; anything else means the request changed what plays.
            if (
                state is not None
                and state.state in PAUSED
                and (item is None or _content(state) == item)
            ):
                self.hass.async_create_task(self._call(player, "media_play"), "libreecho resume book")

    @callback
    def _service_called(self, event: Event) -> None:
        if not self._paused or event.context.id in self._ours:
            return
        if event.data.get("domain") not in ("media_player", MA):
            return
        data = event.data.get("service_data") or {}
        ids = data.get(ATTR_ENTITY_ID)
        if ids is None:
            # Aimed by area or device: it could be ours, so stay paused.
            self._touched.update(self._paused.values())
            return
        for entity_id in [ids] if isinstance(ids, str) else ids:
            if entity_id in self._paused.values():
                self._touched.add(entity_id)

    async def _call(self, player: str, service: str) -> None:
        context = Context()
        self._ours.append(context.id)
        try:
            await self.hass.services.async_call(
                "media_player", service, {ATTR_ENTITY_ID: player}, blocking=True, context=context
            )
        except HomeAssistantError as err:
            _LOGGER.debug("Could not %s %s: %s", service, player, err)

    async def async_refresh(self) -> None:
        async with self._lock:
            for device in echo_devices(self.hass):
                await self._update(device.id)

    async def _update(self, device_id: str) -> None:
        service = self._service(device_id)
        if service is None:
            return
        want = self.enabled.get(device_id, True) and spoken_player(self.hass, device_id) is not None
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

