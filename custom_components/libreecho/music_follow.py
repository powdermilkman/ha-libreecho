"""Music follows you.

Each person added under the integration (a "Music follow" sub-entry) names a
sensor that says which room they are in, usually Bermuda's area sensor for
their phone or watch. When that room changes and stays the same for
DWELL_SECONDS, and Music Assistant is playing in the room they left, the music
moves to the Music Assistant player in their new room:

- Nobody else is still in the old room: the queue is transferred
  (``music_assistant.transfer_queue``), so the old room goes quiet.
- Someone else's sensor still puts them in the old room: the queue is
  transferred and the old room's player joins the new one as a group member
  (``media_player.join``), so they keep listening. Once nobody is left in the
  old room it leaves the group (``media_player.unjoin``).

Never into a room whose Echo is in Do not disturb, and never when nothing is
playing in the room left behind. Each person has a "Music follows <name>"
switch, off until turned on.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON, STATE_PLAYING
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .const import CONF_LOCATION_ENTITY, DOMAIN, ECHO_MANUFACTURER, SUBENTRY_MUSIC_FOLLOW
from .devices import echo_devices, matches_object_id

_LOGGER = logging.getLogger(__name__)

DWELL_SECONDS = 30
MA_PLATFORM = "music_assistant"
DND_OBJECT_ID = "do_not_disturb"
EVENT_FOLLOWED = f"{DOMAIN}_music_followed"
SIGNAL_FOLLOW_CHANGED = f"{DOMAIN}_music_follow_changed"


@dataclass
class Follower:
    """One tracked person."""

    subentry_id: str
    name: str
    location_entity: str
    enabled: bool = False
    area_id: str | None = None  # where they settled
    pending: str | None = None
    cancel_timer: Callable[[], None] | None = None


@dataclass
class MusicFollow:
    """Moves music after the people who turned it on."""

    hass: HomeAssistant
    entry: ConfigEntry
    people: dict[str, Follower] = field(default_factory=dict)
    # Old room's player -> the area it stays grouped for.
    grouped: dict[str, str] = field(default_factory=dict)
    _unsub: list[Callable[[], None]] = field(default_factory=list)

    @callback
    def async_start(self) -> None:
        for sub in self.entry.subentries.values():
            if sub.subentry_type != SUBENTRY_MUSIC_FOLLOW:
                continue
            person = Follower(sub.subentry_id, sub.title, sub.data[CONF_LOCATION_ENTITY])
            person.area_id = self.area_of_state(self.hass.states.get(person.location_entity))
            self.people[sub.subentry_id] = person
        entities = sorted({p.location_entity for p in self.people.values()})
        if entities:
            self._unsub.append(
                async_track_state_change_event(self.hass, entities, self._location_changed)
            )

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsub:
            unsub()
        self._unsub.clear()
        for person in self.people.values():
            if person.cancel_timer:
                person.cancel_timer()
                person.cancel_timer = None

    @callback
    def async_set_enabled(self, subentry_id: str, enabled: bool) -> None:
        if person := self.people.get(subentry_id):
            person.enabled = enabled
            async_dispatcher_send(self.hass, SIGNAL_FOLLOW_CHANGED)

    # -- where people are ---------------------------------------------------

    def area_of_state(self, state: State | None) -> str | None:
        """The area a location sensor reports: an area_id attribute, or an area name or id as state."""
        if state is None:
            return None
        areas = ar.async_get(self.hass)
        if (area_id := state.attributes.get("area_id")) and areas.async_get_area(area_id):
            return area_id
        value = (state.state or "").strip()
        if not value:
            return None
        if areas.async_get_area(value):
            return value
        if area := areas.async_get_area_by_name(value):
            return area.id
        for area in areas.async_list_areas():
            if value.casefold() in (alias.casefold() for alias in area.aliases):
                return area.id
        return None

    @callback
    def _location_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        area_id = self.area_of_state(event.data["new_state"])
        for person in self.people.values():
            if person.location_entity != entity_id:
                continue
            if person.cancel_timer:
                person.cancel_timer()
                person.cancel_timer = None
            person.pending = area_id
            if area_id == person.area_id:
                continue
            person.cancel_timer = async_call_later(
                self.hass, DWELL_SECONDS, self._settle_job(person.subentry_id)
            )

    def _settle_job(self, subentry_id: str) -> Callable[[Any], None]:
        @callback
        def settle(_now: Any) -> None:
            person = self.people.get(subentry_id)
            if person is None:
                return
            person.cancel_timer = None
            old, new = person.area_id, person.pending
            person.area_id = new
            self.hass.async_create_task(self._moved(person, old, new), "libreecho music follow")

        return settle

    # -- moving the music ---------------------------------------------------

    async def _moved(self, person: Follower, old: str | None, new: str | None) -> None:
        await self._ungroup_empty_rooms()
        if not person.enabled or old is None or new is None or old == new:
            return
        source = self._playing_player(old)
        if source is None:
            return
        target = self._player(new)
        if target is None or target == source:
            _LOGGER.debug("No Music Assistant player in area %s", new)
            return
        if self._dnd_on(new):
            _LOGGER.debug("Not following %s into %s: Do not disturb", person.name, new)
            return
        stays = any(
            p.area_id == old for p in self.people.values() if p.subentry_id != person.subentry_id
        )
        await self.hass.services.async_call(
            MA_PLATFORM,
            "transfer_queue",
            {"entity_id": target, "source_player": source, "auto_play": True},
            blocking=True,
        )
        if stays:
            await self.hass.services.async_call(
                "media_player",
                "join",
                {"entity_id": target, "group_members": [source]},
                blocking=True,
            )
            self.grouped[source] = old
        self.hass.bus.async_fire(
            EVENT_FOLLOWED,
            {
                "person": person.name,
                "from_area": old,
                "to_area": new,
                "from_player": source,
                "to_player": target,
                "shared": stays,
            },
        )

    async def _ungroup_empty_rooms(self) -> None:
        occupied = {p.area_id for p in self.people.values()}
        for player, area_id in list(self.grouped.items()):
            if area_id in occupied:
                continue
            del self.grouped[player]
            await self.hass.services.async_call(
                "media_player", "unjoin", {"entity_id": player}, blocking=True
            )

    def _players(self) -> list[tuple[str, str | None]]:
        """Music Assistant players with their area (or the area of the Echo of the same name)."""
        entities = er.async_get(self.hass)
        devices = dr.async_get(self.hass)
        echo_areas = {
            (d.name_by_user or d.name or "").casefold(): d.area_id
            for d in echo_devices(self.hass)
            if d.area_id
        }
        found = []
        for entry in entities.entities.values():
            if entry.platform != MA_PLATFORM or entry.domain != "media_player" or entry.disabled:
                continue
            area_id = entry.area_id
            device = devices.async_get(entry.device_id) if entry.device_id else None
            if area_id is None and device is not None:
                area_id = device.area_id
            if area_id is None and device is not None:
                area_id = echo_areas.get((device.name_by_user or device.name or "").casefold())
            found.append((entry.entity_id, area_id))
        return sorted(found)

    def _player(self, area_id: str) -> str | None:
        return next((e for e, a in self._players() if a == area_id), None)

    def _playing_player(self, area_id: str) -> str | None:
        for entity_id, area in self._players():
            state = self.hass.states.get(entity_id)
            if area == area_id and state is not None and state.state == STATE_PLAYING:
                return entity_id
        return None

    def _dnd_on(self, area_id: str) -> bool:
        entities = er.async_get(self.hass)
        devices = dr.async_get(self.hass)
        for entry in entities.entities.values():
            if (
                entry.platform != "esphome"
                or entry.domain != "switch"
                or not matches_object_id(entry.unique_id, DND_OBJECT_ID)
            ):
                continue
            device = devices.async_get(entry.device_id) if entry.device_id else None
            if device is None or (device.manufacturer or "").lower() != ECHO_MANUFACTURER:
                continue
            if (entry.area_id or device.area_id) != area_id:
                continue
            state = self.hass.states.get(entry.entity_id)
            if state is not None and state.state == STATE_ON:
                return True
        return False
