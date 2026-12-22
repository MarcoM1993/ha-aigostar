"""Number platform for Aigostar: the auto-off timer of smart fans."""
from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DEVICE_TYPE_FAN,
    DOMAIN,
    FAN_COMMAND_GRACE_SECONDS,
    FAN_TIMER_MAX_HOURS,
    PROP_FAN_TIMER,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_int
from .entity import AigostarEntity, async_setup_device_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AigostarCoordinator = hass.data[DOMAIN][entry.entry_id]

    def _factory(dev_data: AigostarDeviceData) -> list[AigostarFanTimer]:
        if dev_data.device_type != DEVICE_TYPE_FAN:
            return []
        return [AigostarFanTimer(coordinator, dev_data)]

    async_setup_device_entities(entry, coordinator, async_add_entities, _factory)


class AigostarFanTimer(AigostarEntity, NumberEntity):
    """Hours until an Aigostar fan switches itself off (0 = no timer)."""

    _attr_translation_key = "auto_off_timer"
    _attr_icon = "mdi:timer-outline"
    _attr_native_min_value = 0
    _attr_native_max_value = FAN_TIMER_MAX_HOURS
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_mode = NumberMode.SLIDER
    _command_grace_seconds = FAN_COMMAND_GRACE_SECONDS

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
    ) -> None:
        super().__init__(coordinator, dev_data, unique_id_suffix="timer")
        self._value: int | None = None
        self._apply_initial_props(dev_data)

    @property
    def native_value(self) -> int | None:
        return self._value

    def _apply_props(self, props: dict[str, Any]) -> None:
        if PROP_FAN_TIMER in props:
            value = to_int(props[PROP_FAN_TIMER])
            if value is not None:
                self._value = max(0, min(FAN_TIMER_MAX_HOURS, value))

    async def async_set_native_value(self, value: float) -> None:
        hours = max(0, min(FAN_TIMER_MAX_HOURS, round(value)))
        if not await self._async_send({PROP_FAN_TIMER: hours}):
            return
        self._value = hours
        self.async_write_ha_state()
