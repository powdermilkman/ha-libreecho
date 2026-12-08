"""Give each Echo the name it has in Home Assistant.

When the owner renames an Echo's device in Home Assistant, the new name is
sent to the Echo's "Device name" text entity (firmware key 250). The Echo
turns it into its hostname ("Enrie's office echo" -> enries-office-echo),
which is also its ESPHome name and its .local address.

Only a name the owner set (the device's name_by_user) is sent; the name the
Echo reports itself is never written back. Writes are skipped when the Echo
already holds that hostname, so renaming never loops. An Echo that is offline
gets the name when its entity comes back.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
import re

from homeassistant.components.text import (
    ATTR_VALUE,
    DOMAIN as TEXT_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from .const import DEVICE_NAME_OBJECT_ID
from .devices import ESPHOME_DOMAIN, echo_devices, matches_object_id

_LOGGER = logging.getLogger(__name__)


def hostname_for(name: str) -> str:
    """The hostname the Echo makes of a name (same rule as its firmware)."""
    name = re.sub(r"['‘’]", "", name)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower())
    return slug.strip("-")[:63].rstrip("-")


class NameSync:
    """Send owner-set device names to the Echos."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._unsubs: list[Callable[[], None]] = []
        self._tracker: Callable[[], None] | None = None
        self._tracked: frozenset[str] = frozenset()
        # Name entity id -> device id.
        self._entities: dict[str, str] = {}
        # Hostnames sent and not yet shown by the Echo, by device id.
        self._sent: dict[str, str] = {}

    @callback
    def async_start(self) -> None:
        bus = self.hass.bus
        self._unsubs += [
            bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._device_updated),
            bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._entity_updated),
        ]
        self._refresh(push=True)

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._tracker:
            self._tracker()
            self._tracker = None

    @callback
    def _name_entity(self, device_id: str) -> str | None:
        for entity in er.async_entries_for_device(er.async_get(self.hass), device_id):
            if (
                entity.platform == ESPHOME_DOMAIN
                and entity.domain == TEXT_DOMAIN
                and matches_object_id(entity.unique_id, DEVICE_NAME_OBJECT_ID)
            ):
                return entity.entity_id
        return None

    @callback
    def _refresh(self, push: bool = False, only: str | None = None) -> None:
        self._entities = {}
        for device in echo_devices(self.hass):
            if entity_id := self._name_entity(device.id):
                self._entities[entity_id] = device.id
        tracked = frozenset(self._entities)
        if tracked != self._tracked:
            if self._tracker:
                self._tracker()
            self._tracker = (
                async_track_state_change_event(self.hass, list(tracked), self._state_changed)
                if tracked
                else None
            )
            self._tracked = tracked
        if push:
            for entity_id, device_id in self._entities.items():
                if only is None or device_id == only:
                    self._push(device_id, entity_id)

    @callback
    def _device_updated(self, event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        device_id = event.data["device_id"]
        if event.data["action"] == "remove":
            self._sent.pop(device_id, None)
            self._refresh()
            return
        changes = event.data.get("changes", {})
        if event.data["action"] == "create" or {"name_by_user", "manufacturer", "config_entries"} & set(changes):
            self._refresh(push=True, only=device_id)

    @callback
    def _entity_updated(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if event.data["action"] in ("create", "update"):
            entity = er.async_get(self.hass).async_get(event.data["entity_id"])
            if entity is None or entity.platform != ESPHOME_DOMAIN or entity.domain != TEXT_DOMAIN:
                return
            self._refresh(push=True, only=entity.device_id)
        else:
            self._refresh()

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        if (device_id := self._entities.get(entity_id)) is None:
            return
        new = event.data["new_state"]
        if new is not None and self._sent.get(device_id) == new.state:
            del self._sent[device_id]
        old = event.data["old_state"]
        if old is None or old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            # Back online: it may have missed a rename.
            self._push(device_id, entity_id)

    @callback
    def _push(self, device_id: str, entity_id: str) -> None:
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None or not device.name_by_user:
            return
        want = hostname_for(device.name_by_user)
        state = self.hass.states.get(entity_id)
        if not want or state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        if state.state == want or self._sent.get(device_id) == want:
            return
        self._sent[device_id] = want
        _LOGGER.debug("Naming %s %s", entity_id, want)
        self.hass.async_create_task(
            self._send(device_id, entity_id, device.name_by_user, want), eager_start=False
        )

    async def _send(self, device_id: str, entity_id: str, name: str, want: str) -> None:
        try:
            await self.hass.services.async_call(
                TEXT_DOMAIN,
                SERVICE_SET_VALUE,
                {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: name[:63]},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001 - try again on the next change
            _LOGGER.warning("Could not set the name on %s: %s", entity_id, err)
            if self._sent.get(device_id) == want:
                del self._sent[device_id]
