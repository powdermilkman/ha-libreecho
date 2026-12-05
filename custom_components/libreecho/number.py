"""A "Sleep timer" number on each voice device: minutes until playback stops.

Set it to start or change the timer (with the 2 minute fade); set 0 to cancel.
It reads the minutes left. On an Echo with the on-device timer it follows the
Echo's own "Sleep timer" sensor.
"""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .adapters import DeviceAdapter, async_get_adapter, async_get_voice_devices
from .const import DOMAIN
from .sleep_timer import MINUTES_MAX, SIGNAL_SLEEP, SleepTimers


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One per voice device, including devices added later."""
    added: set[str] = set()

    @callback
    def add(adapters: list[DeviceAdapter]) -> None:
        registry = dr.async_get(hass)
        new = []
        for adapter in adapters:
            if adapter.device_id in added or (device := registry.async_get(adapter.device_id)) is None:
                continue
            added.add(adapter.device_id)
            new.append(SleepTimerNumber(device))
        if new:
            async_add_entities(new)

    add(async_get_voice_devices(hass))

    @callback
    def device_changed(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["action"] == "remove":
            return
        if (adapter := async_get_adapter(hass, event.data["device_id"])) is not None:
            add([adapter])

    entry.async_on_unload(hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, device_changed))


class SleepTimerNumber(NumberEntity):
    """Minutes until this device's playback fades out and stops."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "sleep_timer"
    _attr_icon = "mdi:sleep"
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = MINUTES_MAX
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, device: dr.DeviceEntry) -> None:
        self._device_id = device.id
        self._attr_unique_id = f"{device.id}-sleep_timer"
        # The device belongs to ESPHome (or another integration): attach, don't claim.
        self.device_entry = device
        self._unsub_sensor = None

    @property
    def _timers(self) -> SleepTimers:
        return self.hass.data[DOMAIN]["sleep"]

    @property
    def _adapter(self) -> DeviceAdapter | None:
        return async_get_adapter(self.hass, self._device_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_SLEEP.format(self._device_id), self._follow)
        )
        self._follow()
        self.async_on_remove(self._drop_sensor)

    @callback
    def _drop_sensor(self) -> None:
        if self._unsub_sensor is not None:
            self._unsub_sensor()
            self._unsub_sensor = None

    @callback
    def _follow(self) -> None:
        """(Re)follow the Echo's sensor, which may appear after a firmware update."""
        self._drop_sensor()
        sensor = self._timers.echo_sensor(self._device_id)
        if sensor is not None:

            @callback
            def changed(_event: Event[EventStateChangedData]) -> None:
                self.async_write_ha_state()

            self._unsub_sensor = async_track_state_change_event(self.hass, [sensor], changed)
        if self.hass is not None and self.entity_id:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._adapter is not None

    @property
    def native_value(self) -> float | None:
        adapter = self._adapter
        return float(self._timers.minutes_left(adapter)) if adapter else None

    async def async_set_native_value(self, value: float) -> None:
        adapter = self._adapter
        if adapter is None:
            return
        minutes = int(value)
        if minutes <= 0:
            await self._timers.async_cancel(adapter)
        else:
            await self._timers.async_start(adapter, minutes)
        self.async_write_ha_state()
