"""
Light platform for Aigostar — multi-device support via DataUpdateCoordinator.

Supported TSL properties (TG7100C):
  - LightSwitch      bool  0/1
  - Brightness       int   1-100
  - ColorTemperature int   0-100  (0=warm 2700K, 100=cool 6500K)
  - LightMode        enum  0=white 1=color (only white supported on this model)
"""
from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    AIGO_BRIGHT_MAX,
    AIGO_BRIGHT_MIN,
    COMMAND_SHADOW_GRACE_SECONDS,
    DOMAIN,
    HA_BRIGHT_MAX,
    KELVIN_COOL,
    KELVIN_WARM,
    PROP_BRIGHTNESS,
    PROP_COLOR_TEMP,
    PROP_LIGHT_MODE,
    PROP_SWITCH,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AigostarCoordinator = hass.data[DOMAIN][entry.entry_id]
    known_ids: set[str] = set()

    @callback
    def _async_discover_new_entities() -> None:
        current_data = coordinator.data or {}
        new_entities: list[AigostarLight] = []
        for iot_id, dev_data in current_data.items():
            if iot_id not in known_ids:
                known_ids.add(iot_id)
                new_entities.append(AigostarLight(coordinator, dev_data))
        if new_entities:
            _LOGGER.info("Aigostar: adding %d light entities", len(new_entities))
            async_add_entities(new_entities)

    _async_discover_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_async_discover_new_entities))


class AigostarLight(CoordinatorEntity[AigostarCoordinator], LightEntity):
    """Aigostar smart bulb."""

    _attr_has_entity_name = True
    _attr_name = None  # Use device name as entity name
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_min_color_temp_kelvin = KELVIN_WARM
    _attr_max_color_temp_kelvin = KELVIN_COOL

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
    ) -> None:
        super().__init__(coordinator)
        self._iot_id = dev_data.iot_id
        self._attr_unique_id = dev_data.iot_id

        raw = dev_data.raw_device or {}
        name = raw.get("nickName") or raw.get("deviceName") or dev_data.iot_id[:12]
        product_name = raw.get("productName") or raw.get("categoryName") or "Smart Bulb"
        fw_version = raw.get("firmwareVersion") or raw.get("moduleVersion") or None

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev_data.iot_id)},
            name=name,
            manufacturer="Aigostar",
            model=product_name,
            sw_version=fw_version,
        )

        self._is_on: bool = False
        self._brightness: int = 255
        self._color_temp_k: int = 4000
        self._online: bool = dev_data.online
        self._last_command_mono: float | None = None
        self._last_offline_mono: float | None = None

        if dev_data.online and dev_data.properties:
            self._apply_props(dev_data.properties)

    # ------------------------------------------------------------------
    # Conversions
    # ------------------------------------------------------------------

    @staticmethod
    def _aigo_to_ha_brightness(v: int) -> int:
        v = max(AIGO_BRIGHT_MIN, min(AIGO_BRIGHT_MAX, v))
        pct = (v - AIGO_BRIGHT_MIN) / (AIGO_BRIGHT_MAX - AIGO_BRIGHT_MIN)
        return max(1, round(pct * HA_BRIGHT_MAX))

    @staticmethod
    def _ha_to_aigo_brightness(v: int) -> int:
        """Exact inverse of _aigo_to_ha_brightness, so a round-trip is stable."""
        pct = max(0, min(HA_BRIGHT_MAX, v)) / HA_BRIGHT_MAX
        return AIGO_BRIGHT_MIN + round(pct * (AIGO_BRIGHT_MAX - AIGO_BRIGHT_MIN))

    @staticmethod
    def _aigo_to_kelvin(v: int) -> int:
        """0 = warm 2700K, 100 = cool 6500K."""
        pct = v / 100.0
        return round(KELVIN_WARM + pct * (KELVIN_COOL - KELVIN_WARM))

    @staticmethod
    def _kelvin_to_aigo(k: int) -> int:
        pct = (k - KELVIN_WARM) / (KELVIN_COOL - KELVIN_WARM)
        return max(0, min(100, round(pct * 100)))

    # ------------------------------------------------------------------
    # HA properties
    # ------------------------------------------------------------------

    @property
    def is_on(self) -> bool:
        return self._is_on

    @property
    def brightness(self) -> int:
        return self._brightness

    @property
    def color_temp_kelvin(self) -> int:
        return self._color_temp_k

    @property
    def available(self) -> bool:
        return super().available and self._online

    # ------------------------------------------------------------------
    # Coordinator updates
    # ------------------------------------------------------------------

    def _apply_props(self, props: dict[str, Any]) -> None:
        if PROP_SWITCH in props:
            self._is_on = bool(props[PROP_SWITCH])
        if PROP_BRIGHTNESS in props:
            self._brightness = self._aigo_to_ha_brightness(int(props[PROP_BRIGHTNESS]))
        if PROP_COLOR_TEMP in props:
            self._color_temp_k = self._aigo_to_kelvin(int(props[PROP_COLOR_TEMP]))

    @callback
    def _handle_coordinator_update(self) -> None:
        dev_data = (self.coordinator.data or {}).get(self._iot_id)
        if dev_data is None:
            self._online = False
            self.async_write_ha_state()
            return

        # Ignore an overlapping poll that started before a command detected offline state
        if (
            self._last_offline_mono is not None
            and self._last_offline_mono > dev_data.poll_started_mono
        ):
            self._online = False
            self.async_write_ha_state()
            return

        self._online = dev_data.online

        # Only apply cloud shadow when online and after recent command shadow propagation
        if dev_data.online and dev_data.properties:
            if (
                self._last_command_mono is None
                or dev_data.poll_started_mono
                >= self._last_command_mono + COMMAND_SHADOW_GRACE_SECONDS
            ):
                self._apply_props(dev_data.properties)

        self.async_write_ha_state()

    @callback
    def _mark_offline_from_command(self) -> None:
        self._last_offline_mono = time.monotonic()
        self._online = False
        self.async_write_ha_state()

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def async_turn_on(self, **kwargs: Any) -> None:
        items: dict[str, Any] = {PROP_SWITCH: 1}
        new_brightness: int | None = None
        new_color_temp_k: int | None = None

        if ATTR_BRIGHTNESS in kwargs:
            new_brightness = int(kwargs[ATTR_BRIGHTNESS])
            items[PROP_BRIGHTNESS] = self._ha_to_aigo_brightness(new_brightness)

        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            new_color_temp_k = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            items[PROP_COLOR_TEMP] = self._kelvin_to_aigo(new_color_temp_k)
            items[PROP_LIGHT_MODE] = 0  # white mode

        ok = await self.coordinator.async_set_device_properties(self._iot_id, items)
        if not ok:
            self._mark_offline_from_command()
            return

        self._last_command_mono = time.monotonic()
        self._last_offline_mono = None
        self._is_on = True
        if new_brightness is not None:
            self._brightness = new_brightness
        if new_color_temp_k is not None:
            self._color_temp_k = new_color_temp_k
        self._online = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        ok = await self.coordinator.async_set_device_properties(
            self._iot_id,
            {PROP_SWITCH: 0},
        )
        if not ok:
            self._mark_offline_from_command()
            return

        self._last_command_mono = time.monotonic()
        self._last_offline_mono = None
        self._is_on = False
        self._online = True
        self.async_write_ha_state()
