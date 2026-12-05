"""What a plugin may do: ``LibreEchoAPI``.

Everything a plugin does to a voice device goes through here, so the same
rules apply to every plugin: do not disturb is respected for anything that
isn't asked for, inputs are checked before an Echo sees them, and devices are
reached through their adapter (adapters.py), so Echos and other Assist
satellites work alike.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .. import models
from ..const import DND_OBJECT_ID, DOMAIN
from ..adapters import DeviceAdapter, NotSupported, async_get_adapter, async_resolve
from ..devices import matches_object_id

if TYPE_CHECKING:
    from ..people import People
    from .host import PluginHost

_LOGGER = logging.getLogger(__name__)


class LibreEchoAPI:
    """One per plugin; ``key`` is the plugin's, for its per-person settings."""

    def __init__(self, hass: HomeAssistant, host: PluginHost, key: str) -> None:
        self.hass = hass
        self._host = host
        self.key = key

    # -- people ----------------------------------------------------------

    @property
    def people(self) -> People:
        return self.hass.data["libreecho"]["people"]

    def person_setting(self, person_id: str, field: str, default: Any = None) -> Any:
        """This plugin's per-person setting for someone."""
        return self._host.person_settings(self.key, person_id).get(field, default)

    def people_with(self, field: str) -> dict[str, Any]:
        """Person id -> value, for everyone with this setting filled in."""
        return {
            person_id: values[field]
            for person_id, values in self._host.settings_of(self.key).items()
            if values.get(field) not in (None, "")
        }

    # -- devices ---------------------------------------------------------

    def device(self, device_id: str | None) -> DeviceAdapter | None:
        return async_get_adapter(self.hass, device_id)

    def targets(
        self,
        *,
        device_ids: list[str] | None = None,
        area_ids: list[str] | None = None,
        person_id: str | None = None,
    ) -> list[DeviceAdapter]:
        """Devices named directly, by area, or the one a person was last heard on."""
        return async_resolve(
            self.hass, device_ids=device_ids, area_ids=area_ids, nearest_person_id=person_id
        )

    def in_dnd(self, device: DeviceAdapter) -> bool:
        """Whether do not disturb is on for an Echo (other devices have none)."""
        for entity in er.async_entries_for_device(er.async_get(self.hass), device.device_id):
            if entity.domain == "switch" and matches_object_id(entity.unique_id, DND_OBJECT_ID):
                state = self.hass.states.get(entity.entity_id)
                return state is not None and state.state == "on"
        return False

    async def async_say(
        self, text: str, targets: list[DeviceAdapter], *, respect_dnd: bool = True
    ) -> list[str]:
        """Speak on each target; returns the device ids that spoke."""
        return await self._each(targets, respect_dnd, lambda d: d.async_say(text))

    async def async_play_sound(
        self,
        targets: list[DeviceAdapter],
        *,
        name: str | None = None,
        url: str | None = None,
        respect_dnd: bool = True,
    ) -> list[str]:
        return await self._each(targets, respect_dnd, lambda d: d.async_play_sound(name, url))

    async def async_glow(
        self,
        targets: list[DeviceAdapter],
        name: str,
        colour: str = "#FFB000",
        effect: str = "breathe",
        brightness: int = 60,
        minutes: int = 0,
    ) -> list[str]:
        """A named glow until cleared (or ``minutes``). Held back during DND."""
        return await self._each(
            targets, True, lambda d: d.async_glow(name, colour, effect, brightness, minutes)
        )

    async def async_clear_glow(self, targets: list[DeviceAdapter], name: str) -> list[str]:
        return await self._each(targets, False, lambda d: d.async_clear_glow(name))

    async def async_sleep_timer(
        self, targets: list[DeviceAdapter], minutes: int, fade_seconds: int = 120
    ) -> list[str]:
        """Fade out and stop playback after ``minutes`` (1-720) on each target.

        Runs on the Echo where its firmware can (smooth fade, dimming ring),
        otherwise in Home Assistant on the device's (or its area's) player.
        """
        timers = self.hass.data[DOMAIN]["sleep"]
        return await self._each(
            targets, False, lambda d: timers.async_start(d, minutes, fade_seconds)
        )

    async def async_cancel_sleep_timer(self, targets: list[DeviceAdapter]) -> list[str]:
        timers = self.hass.data[DOMAIN]["sleep"]
        return await self._each(targets, False, timers.async_cancel)

    async def _each(self, targets, respect_dnd, call) -> list[str]:
        done: list[str] = []
        for device in targets:
            if respect_dnd and self.in_dnd(device):
                _LOGGER.debug("%s: %s is in do not disturb", self.key, device.name)
                continue
            try:
                await call(device)
            except NotSupported as err:
                _LOGGER.debug("%s: %s", self.key, err)
                continue
            except HomeAssistantError as err:
                _LOGGER.warning("%s: %s failed: %s", self.key, device.name, err)
                continue
            done.append(device.device_id)
        return done

    # -- models ----------------------------------------------------------

    async def async_ask_model(self, role: str, prompt: str, **kwargs: Any) -> Any:
        """Ask the model for a role (models.VOICE, RESEARCH or BACKGROUND)."""
        return await models.async_ask(self.hass, role, prompt, task_name=self.key, **kwargs)
