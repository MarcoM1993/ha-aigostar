"""
Water heater platform for Aigostar smart kettles.

TSL properties (verified on an Aigostar 1.7 L / 2200 W smart kettle):
  - HeatingSwitch       bool  0/1  boil
  - temperature         int   °C   current water temperature
  - Target_temperature  int   °C   target temperature, 40-100
  - heatpreservation    bool  0/1  keep warm (switch platform)
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.water_heater import (
    STATE_ELECTRIC,
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_TEMPERATURE,
    PRECISION_WHOLE,
    STATE_OFF,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DEVICE_TYPE_KETTLE,
    DOMAIN,
    KETTLE_MAX_TEMP,
    KETTLE_MIN_TEMP,
    PROP_KETTLE_HEATING,
    PROP_KETTLE_TARGET,
    PROP_KETTLE_TEMP,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_bool, to_number
from .entity import AigostarEntity, async_setup_device_entities

ATTR_OPERATION_MODE = "operation_mode"

# HA 2026.11 renamed the temperature members to native_* and will drop the old
# names in 2027.11. Use whichever the running HA has, so the integration works
# on the minimum supported version without deprecation warnings on newer ones.
if hasattr(WaterHeaterEntity, "native_current_temperature"):
    _ATTR_UNIT = "_attr_native_temperature_unit"
    _ATTR_CURRENT = "_attr_native_current_temperature"
    _ATTR_TARGET = "_attr_native_target_temperature"
else:
    _ATTR_UNIT = "_attr_temperature_unit"
    _ATTR_CURRENT = "_attr_current_temperature"
    _ATTR_TARGET = "_attr_target_temperature"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AigostarCoordinator = hass.data[DOMAIN][entry.entry_id]

    def _factory(dev_data: AigostarDeviceData) -> list[AigostarKettle]:
        if dev_data.device_type != DEVICE_TYPE_KETTLE:
            return []
        return [AigostarKettle(coordinator, dev_data)]

    async_setup_device_entities(entry, coordinator, async_add_entities, _factory)


class AigostarKettle(AigostarEntity, WaterHeaterEntity):
    """Aigostar smart kettle: boil on/off and target temperature."""

    _attr_name = None  # Use device name as entity name
    _attr_supported_features = (
        WaterHeaterEntityFeature.TARGET_TEMPERATURE
        | WaterHeaterEntityFeature.OPERATION_MODE
        | WaterHeaterEntityFeature.ON_OFF
    )
    _attr_operation_list = [STATE_OFF, STATE_ELECTRIC]
    _attr_min_temp = KETTLE_MIN_TEMP
    _attr_max_temp = KETTLE_MAX_TEMP
    _attr_precision = PRECISION_WHOLE

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
    ) -> None:
        super().__init__(coordinator, dev_data)
        setattr(self, _ATTR_UNIT, UnitOfTemperature.CELSIUS)
        self._heating: bool = False
        self._current_temp: float | None = None
        self._target_temp: float | None = None
        self._apply_initial_props(dev_data)
        self._sync_attrs()

    def _sync_attrs(self) -> None:
        setattr(self, _ATTR_CURRENT, self._current_temp)
        setattr(self, _ATTR_TARGET, self._target_temp)

    @property
    def current_operation(self) -> str:
        return STATE_ELECTRIC if self._heating else STATE_OFF

    # ------------------------------------------------------------------
    # Coordinator updates
    # ------------------------------------------------------------------

    def _apply_props(self, props: dict[str, Any]) -> None:
        if PROP_KETTLE_HEATING in props:
            heating = to_bool(props[PROP_KETTLE_HEATING])
            if heating is not None:
                self._heating = heating
        if PROP_KETTLE_TEMP in props:
            current = to_number(props[PROP_KETTLE_TEMP])
            if current is not None:
                self._current_temp = current
        if PROP_KETTLE_TARGET in props:
            target = to_number(props[PROP_KETTLE_TARGET])
            if target is not None:
                self._target_temp = target
        self._sync_attrs()

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _async_set_heating(self, heating: bool) -> None:
        if not await self._async_send({PROP_KETTLE_HEATING: 1 if heating else 0}):
            return
        self._heating = heating
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set_heating(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set_heating(False)

    def _heating_for_mode(self, operation_mode: str) -> bool:
        if operation_mode not in (STATE_OFF, STATE_ELECTRIC):
            raise ServiceValidationError(
                f"Unsupported operation mode {operation_mode!r}, "
                f"use {STATE_OFF!r} or {STATE_ELECTRIC!r}"
            )
        return operation_mode == STATE_ELECTRIC

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        await self._async_set_heating(self._heating_for_mode(operation_mode))

    async def async_set_temperature(self, **kwargs: Any) -> None:
        items: dict[str, Any] = {}
        target: int | None = None
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            target = max(KETTLE_MIN_TEMP, min(KETTLE_MAX_TEMP, round(float(temperature))))
            items[PROP_KETTLE_TARGET] = target
        if (operation_mode := kwargs.get(ATTR_OPERATION_MODE)) is not None:
            items[PROP_KETTLE_HEATING] = 1 if self._heating_for_mode(operation_mode) else 0
        if not items or not await self._async_send(items):
            return
        if target is not None:
            self._target_temp = float(target)
        if PROP_KETTLE_HEATING in items:
            self._heating = bool(items[PROP_KETTLE_HEATING])
        self._sync_attrs()
        self.async_write_ha_state()
