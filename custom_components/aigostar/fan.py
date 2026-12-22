"""
Fan platform for Aigostar smart fans.

TSL properties (captured via /thing/tsl/get on productKey a1mZFNZz7pq,
categoryKey "fan"):
  powerstate             bool  rw  0=off 1=on
  windspeed              enum  rw  1 | 2 | 3
  mode                   enum  rw  0=normal wind, 1=natural wind, 2=sleep wind
  angleAutoLROnOff       bool  rw  left/right auto swing
  appointmentClosingTime int   rw  auto-off timer, 0-24 h  (number platform)
  buzzerSwitch           bool  rw  key beep               (switch platform)
  CuTemperature          int   r   onboard temperature: it reads the motor's own
                                   warm air, not the room, so it is not exposed.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.percentage import (
    ordered_list_item_to_percentage,
    percentage_to_ordered_list_item,
)

from .const import (
    DEVICE_TYPE_FAN,
    DOMAIN,
    FAN_COMMAND_GRACE_SECONDS,
    FAN_PRESET_MODES,
    FAN_SPEEDS,
    PROP_FAN_MODE,
    PROP_FAN_OSCILLATE,
    PROP_FAN_POWER,
    PROP_FAN_SPEED,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_bool, to_int
from .entity import AigostarEntity, async_setup_device_entities

PRESET_TO_VALUE = {preset: value for value, preset in FAN_PRESET_MODES.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AigostarCoordinator = hass.data[DOMAIN][entry.entry_id]

    def _factory(dev_data: AigostarDeviceData) -> list[AigostarFan]:
        if dev_data.device_type != DEVICE_TYPE_FAN:
            return []
        return [AigostarFan(coordinator, dev_data)]

    async_setup_device_entities(entry, coordinator, async_add_entities, _factory)


class AigostarFan(AigostarEntity, FanEntity):
    """Aigostar smart fan: on/off, 3 speeds, presets and swing."""

    _attr_name = None  # Use device name as entity name
    _attr_translation_key = "aigostar_fan"
    _attr_preset_modes = list(FAN_PRESET_MODES.values())
    _attr_speed_count = len(FAN_SPEEDS)
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.PRESET_MODE
        | FanEntityFeature.OSCILLATE
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )
    _command_grace_seconds = FAN_COMMAND_GRACE_SECONDS

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
    ) -> None:
        super().__init__(coordinator, dev_data)
        self._is_on: bool = False
        self._speed: int = FAN_SPEEDS[0]
        self._mode: int | None = None
        self._oscillating: bool = False
        self._apply_initial_props(dev_data)

    # ------------------------------------------------------------------
    # HA properties
    # ------------------------------------------------------------------

    @property
    def is_on(self) -> bool:
        return self._is_on

    @property
    def percentage(self) -> int:
        if not self._is_on:
            return 0
        return ordered_list_item_to_percentage(FAN_SPEEDS, self._speed)

    @property
    def preset_mode(self) -> str | None:
        return FAN_PRESET_MODES.get(self._mode) if self._mode is not None else None

    @property
    def oscillating(self) -> bool:
        return self._oscillating

    # ------------------------------------------------------------------
    # Coordinator updates
    # ------------------------------------------------------------------

    def _apply_props(self, props: dict[str, Any]) -> None:
        if PROP_FAN_POWER in props:
            is_on = to_bool(props[PROP_FAN_POWER])
            if is_on is not None:
                self._is_on = is_on
        if PROP_FAN_SPEED in props:
            speed = to_int(props[PROP_FAN_SPEED])
            if speed in FAN_SPEEDS:
                self._speed = speed
        if PROP_FAN_MODE in props:
            mode = to_int(props[PROP_FAN_MODE])
            if mode in FAN_PRESET_MODES:
                self._mode = mode
        if PROP_FAN_OSCILLATE in props:
            oscillating = to_bool(props[PROP_FAN_OSCILLATE])
            if oscillating is not None:
                self._oscillating = oscillating

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _async_apply(self, items: dict[str, Any]) -> None:
        if not await self._async_send(items):
            return
        if PROP_FAN_POWER in items:
            self._is_on = bool(items[PROP_FAN_POWER])
        if PROP_FAN_SPEED in items:
            self._speed = items[PROP_FAN_SPEED]
        if PROP_FAN_MODE in items:
            self._mode = items[PROP_FAN_MODE]
        if PROP_FAN_OSCILLATE in items:
            self._oscillating = bool(items[PROP_FAN_OSCILLATE])
        self.async_write_ha_state()

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        if percentage == 0:
            await self.async_turn_off()
            return
        items: dict[str, Any] = {PROP_FAN_POWER: 1}
        if percentage is not None:
            items[PROP_FAN_SPEED] = percentage_to_ordered_list_item(FAN_SPEEDS, percentage)
        if preset_mode in PRESET_TO_VALUE:
            items[PROP_FAN_MODE] = PRESET_TO_VALUE[preset_mode]
        await self._async_apply(items)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_apply({PROP_FAN_POWER: 0})

    async def async_set_percentage(self, percentage: int) -> None:
        # Overridden as a whole: the default implementation turns the fan off
        # for 0 % and then still sends the speed, i.e. two cloud commands.
        if percentage == 0:
            await self.async_turn_off()
            return
        # Always switch on too: the fan may have turned itself off (auto-off
        # timer) since the last poll, and a speed alone would not start it.
        await self._async_apply(
            {
                PROP_FAN_SPEED: percentage_to_ordered_list_item(FAN_SPEEDS, percentage),
                PROP_FAN_POWER: 1,
            }
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in PRESET_TO_VALUE:
            return
        await self._async_apply({PROP_FAN_MODE: PRESET_TO_VALUE[preset_mode]})

    async def async_oscillate(self, oscillating: bool) -> None:
        await self._async_apply({PROP_FAN_OSCILLATE: 1 if oscillating else 0})
