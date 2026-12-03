"""Keep each Echo's room and its Home Assistant area in step.

The Echo holds its room as the ESPHome "Room" text entity (set in the Echo's
web UI or from Home Assistant). Home Assistant holds the device's area. Rules:

* An area change in Home Assistant (or an area rename) is sent to the Echo.
* A room change on the Echo moves the device to the area with that name or
  alias. If no area matches, a repair asks whether to create it.
* At start, a device that already has an area wins. A device without an area
  takes the Echo's room. With neither, a repair asks which room it is in.

Every write is skipped when the other side already holds the same value, so
the two directions never loop.
"""

from __future__ import annotations

from collections.abc import Callable
import logging

from homeassistant.components.text import (
    ATTR_VALUE,
    DOMAIN as TEXT_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import async_track_state_change_event

from .const import DOMAIN, ISSUE_CHOOSE_ROOM, ISSUE_OLD_FIRMWARE, ISSUE_UNKNOWN_ROOM
from .devices import Echo, async_get_echo, async_get_echoes
from .rooms import echo_room_name, find_area

_LOGGER = logging.getLogger(__name__)


def issue_id(kind: str, device_id: str) -> str:
    """Repair issue id for one Echo."""
    return f"{kind}_{device_id}"


class RoomSync:
    """Two-way sync between Echo rooms and device areas."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Set up the sync; call async_start to begin."""
        self.hass = hass
        self._unsubs: list[Callable[[], None]] = []
        self._room_tracker: Callable[[], None] | None = None
        self._tracked: frozenset[str] = frozenset()
        self._room_entities: dict[str, str] = {}
        # Rooms sent to an Echo (or waiting for it to come back) that its Room
        # entity has not shown yet, by device id.
        self._wanted: dict[str, str] = {}

    @callback
    def async_start(self) -> None:
        """Reconcile every Echo and start listening."""
        bus = self.hass.bus
        self._unsubs += [
            bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._device_updated),
            bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._entity_updated),
            bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, self._area_updated),
        ]
        self._refresh(reconcile=True)

    @callback
    def async_stop(self) -> None:
        """Stop listening."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._room_tracker:
            self._room_tracker()
            self._room_tracker = None

    # -- tracking ---------------------------------------------------------

    @callback
    def _refresh(self, reconcile: bool = False, only: str | None = None) -> None:
        """Re-read the Echo list, track room entities, optionally reconcile."""
        echoes = async_get_echoes(self.hass)
        self._room_entities = {
            echo.room_entity_id: echo.device_id
            for echo in echoes
            if echo.room_entity_id
        }
        tracked = frozenset(self._room_entities)
        if tracked != self._tracked:
            if self._room_tracker:
                self._room_tracker()
            self._room_tracker = (
                async_track_state_change_event(
                    self.hass, list(tracked), self._room_changed
                )
                if tracked
                else None
            )
            self._tracked = tracked
        if reconcile:
            for echo in echoes:
                if only is None or echo.device_id == only:
                    self._reconcile(echo)

    @callback
    def _device_updated(self, event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        device_id = event.data["device_id"]
        if event.data["action"] == "remove":
            self._wanted.pop(device_id, None)
            self._clear_issues(device_id)
            self._refresh()
            return
        echo = async_get_echo(self.hass, device_id)
        if echo is None:
            return
        if event.data["action"] == "create":
            self._refresh(reconcile=True, only=device_id)
            return
        changes = event.data.get("changes", {})
        if "area_id" in changes:
            self._area_changed(echo)
        elif {"manufacturer", "config_entries"} & set(changes):
            self._refresh(reconcile=True, only=device_id)

    @callback
    def _entity_updated(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        # The Room entity appears after the device (or after a firmware update).
        if event.data["action"] not in ("create", "update"):
            return
        entry = er.async_get(self.hass).async_get(event.data["entity_id"])
        if entry is None or entry.device_id is None or entry.domain != TEXT_DOMAIN:
            return
        if entry.entity_id in self._room_entities:
            return
        echo = async_get_echo(self.hass, entry.device_id)
        if echo is not None and echo.room_entity_id == entry.entity_id:
            self._refresh(reconcile=True, only=echo.device_id)

    @callback
    def _area_updated(self, event: Event[ar.EventAreaRegistryUpdatedData]) -> None:
        # An area renamed: every Echo in it gets the new name.
        if event.data["action"] != "update":
            return
        area_id = event.data["area_id"]
        for echo in async_get_echoes(self.hass):
            if echo.area_id == area_id:
                self._push_room(echo)

    # -- directions -------------------------------------------------------

    @callback
    def _reconcile(self, echo: Echo) -> None:
        """Bring one Echo and its device into agreement at start."""
        if echo.room_entity_id is None:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id(ISSUE_OLD_FIRMWARE, echo.device_id),
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_OLD_FIRMWARE,
                translation_placeholders={"name": echo.name},
            )
            return
        ir.async_delete_issue(
            self.hass, DOMAIN, issue_id(ISSUE_OLD_FIRMWARE, echo.device_id)
        )
        if echo.area_id:
            self._push_room(echo)
            return
        room = self._echo_room(echo)
        if room:
            self._take_room(echo, room)
        elif room == "":
            self._ask_for_room(echo)
        # None: the Echo is not connected yet; its first state decides.

    @callback
    def _area_changed(self, echo: Echo) -> None:
        """The device's area changed in Home Assistant."""
        if echo.area_id:
            self._clear_issues(echo.device_id, keep_firmware=True)
            self._push_room(echo)
        else:
            self._ask_for_room(echo)

    @callback
    def _room_changed(self, event: Event[EventStateChangedData]) -> None:
        """The Echo's Room entity changed (web UI, or our own write)."""
        new = event.data["new_state"]
        device_id = self._room_entities.get(event.data["entity_id"])
        if new is None or device_id is None:
            return
        if new.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        echo = async_get_echo(self.hass, device_id)
        if echo is None:
            return
        room = new.state.strip()
        wanted = self._wanted.get(device_id)
        if wanted is not None:
            if room == wanted:
                del self._wanted[device_id]
                return
            old = event.data["old_state"]
            if old is None or old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                # The Echo was away while its area changed here. It comes back
                # with its old room: the area chosen meanwhile wins.
                del self._wanted[device_id]
                self._push_room(echo)
                return
            # Changed on the Echo itself since we asked: that is the newer wish.
            del self._wanted[device_id]
        if not room:
            # Cleared on the Echo: the area stays and is pushed back; an Echo
            # with no area either is asked about.
            if echo.area_id:
                self._push_room(echo)
            else:
                self._ask_for_room(echo)
            return
        self._take_room(echo, room)

    @callback
    def _take_room(self, echo: Echo, room: str) -> None:
        """Move the device to the area named like the Echo's room."""
        area = find_area(self.hass, room)
        if area is None:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id(ISSUE_UNKNOWN_ROOM, echo.device_id),
                data={"device_id": echo.device_id, "room": room},
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_UNKNOWN_ROOM,
                translation_placeholders={"name": echo.name, "room": room},
            )
            return
        ir.async_delete_issue(
            self.hass, DOMAIN, issue_id(ISSUE_UNKNOWN_ROOM, echo.device_id)
        )
        if echo.area_id == area.id:
            # Same area; make the Echo use the area's exact spelling.
            self._push_room(echo)
            return
        _LOGGER.debug("Moving %s to area %s (room set on the Echo)", echo.name, area.name)
        dr.async_get(self.hass).async_update_device(echo.device_id, area_id=area.id)

    @callback
    def _push_room(self, echo: Echo) -> None:
        """Send the device's area name to the Echo's Room entity."""
        if not echo.area_id or not echo.room_entity_id:
            return
        area = ar.async_get(self.hass).async_get_area(echo.area_id)
        if area is None:
            return
        room = echo_room_name(area.name)
        current = self._echo_room(echo)
        if current == room:
            self._wanted.pop(echo.device_id, None)
            return
        if self._wanted.get(echo.device_id) == room:
            # Already sent, or waiting for the Echo to come back.
            return
        self._wanted[echo.device_id] = room
        if current is None:
            # Not connected: a write now would fail. Its first state sends it.
            return
        _LOGGER.debug("Setting %s room to %s", echo.name, room)
        self.hass.async_create_task(
            self._send_room(echo.device_id, echo.room_entity_id, room),
            eager_start=False,
        )

    async def _send_room(self, device_id: str, entity_id: str, room: str) -> None:
        try:
            await self.hass.services.async_call(
                TEXT_DOMAIN,
                SERVICE_SET_VALUE,
                {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: room},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001 - any failure means "try again later"
            _LOGGER.warning("Could not set the room on %s: %s", entity_id, err)
            if self._wanted.get(device_id) == room:
                del self._wanted[device_id]

    @callback
    def _ask_for_room(self, echo: Echo) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id(ISSUE_CHOOSE_ROOM, echo.device_id),
            data={"device_id": echo.device_id},
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_CHOOSE_ROOM,
            translation_placeholders={"name": echo.name},
        )

    @callback
    def _echo_room(self, echo: Echo) -> str | None:
        """The Echo's room, "" when it has none, None while unknown."""
        if not echo.room_entity_id:
            return None
        state = self.hass.states.get(echo.room_entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return state.state.strip()

    @callback
    def _clear_issues(self, device_id: str, keep_firmware: bool = False) -> None:
        kinds = [ISSUE_CHOOSE_ROOM, ISSUE_UNKNOWN_ROOM]
        if not keep_firmware:
            kinds.append(ISSUE_OLD_FIRMWARE)
        for kind in kinds:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(kind, device_id))
