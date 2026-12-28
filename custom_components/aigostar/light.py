"""
Light platform for Aigostar — multi-device support via DataUpdateCoordinator.

Supported TSL properties (TG7100C):
  - LightSwitch      bool    0/1
  - Brightness       int     1-100
  - ColorTemperature int     0-100  (0=warm 2700K, 100=cool 6500K)
  - LightMode        enum    0=white 1=color
  - HSVColor         struct  {Hue:0-360, Saturation:0-100, Value:1-100}  (RGBCCT only)
  - LightType        enum    0=C 1=CW 2=RGB 3=RGBC 4=RGBCW
"""
from __future__ import annotations

import asyncio
from collections.abc import Collection
import logging
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    AIGO_BRIGHT_MAX,
    AIGO_BRIGHT_MIN,
    AIGO_HUE_MAX,
    AIGO_SAT_MAX,
    COLOR_PRODUCT_KEYS,
    DEVICE_TYPE_LIGHT,
    HA_BRIGHT_MAX,
    HSV_KEY_HUE,
    HSV_KEY_SATURATION,
    HSV_KEY_VALUE,
    KELVIN_COOL,
    KELVIN_WARM,
    LIGHT_MODE_COLOR,
    LIGHT_MODE_WHITE,
    LIGHT_TYPES,
    LIGHT_TYPES_WITH_COLOR,
    NET_TYPE_BT,
    PROP_BRIGHTNESS,
    PROP_BRIGHTNESS_LC,
    PROP_COLOR_TEMP,
    PROP_COLOR_TEMP_LC,
    PROP_HSV_COLOR,
    PROP_LIGHT_MODE,
    PROP_LIGHT_TYPE,
    PROP_SWITCH,
    PROP_SWITCH_LC,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData, get_coordinator
from .devices import to_bool, to_int, to_number, to_struct
from .entity import AigostarEntity, async_setup_device_entities

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = get_coordinator(hass, entry)
    async_setup_device_entities(
        hass,
        entry,
        coordinator,
        async_add_entities,
        "light",
        {DEVICE_TYPE_LIGHT: (None,)},
        lambda dev_data: [AigostarLight(coordinator, dev_data)],
    )


# The identifiers a light may use for each role, TG7100C name first
SWITCH_IDS = (PROP_SWITCH, PROP_SWITCH_LC)
BRIGHTNESS_IDS = (PROP_BRIGHTNESS, PROP_BRIGHTNESS_LC)
COLOR_TEMP_IDS = (PROP_COLOR_TEMP, PROP_COLOR_TEMP_LC)


def light_property_names(
    reported: Collection[str], net_type: Any = None
) -> dict[str, str | None]:
    """Map each TG7100C identifier to the one this light uses (None: never sent)."""

    def pick(candidates: tuple[str, ...], default: str) -> str:
        return next((name for name in candidates if name in reported), default)

    mesh = str(net_type or "").strip().upper() == NET_TYPE_BT
    switch = pick(SWITCH_IDS, PROP_SWITCH_LC if mesh else PROP_SWITCH)
    lower_camel = switch == PROP_SWITCH_LC
    return {
        PROP_SWITCH: switch,
        PROP_BRIGHTNESS: pick(
            BRIGHTNESS_IDS, PROP_BRIGHTNESS_LC if lower_camel else PROP_BRIGHTNESS
        ),
        PROP_COLOR_TEMP: pick(
            COLOR_TEMP_IDS, PROP_COLOR_TEMP_LC if lower_camel else PROP_COLOR_TEMP
        ),
        PROP_LIGHT_MODE: (
            PROP_LIGHT_MODE if not lower_camel or PROP_LIGHT_MODE in reported else None
        ),
    }


def light_type_color_support(props: dict[str, Any]) -> bool | None:
    """Colour support as the bulb's own LightType states it, or None."""
    if PROP_LIGHT_TYPE not in props or isinstance(props[PROP_LIGHT_TYPE], bool):
        return None
    light_type = to_number(props[PROP_LIGHT_TYPE])
    if light_type is None or not light_type.is_integer() or int(light_type) not in LIGHT_TYPES:
        return None
    return int(light_type) in LIGHT_TYPES_WITH_COLOR


def hsv_color_support(props: dict[str, Any]) -> bool | None:
    """Guess from a property snapshot whether a bulb can do colour."""
    if PROP_HSV_COLOR in props:
        hsv = to_struct(props[PROP_HSV_COLOR])
        if (
            hsv is not None
            and to_number(hsv.get(HSV_KEY_HUE)) is not None
            and to_number(hsv.get(HSV_KEY_SATURATION)) is not None
        ):
            return True
        return None
    if PROP_LIGHT_MODE in props or (PROP_SWITCH in props and PROP_BRIGHTNESS in props):
        return False
    return None


def detect_color_support(props: dict[str, Any]) -> bool | None:
    """Decide from a property snapshot whether a bulb can do colour."""
    stated = light_type_color_support(props)
    guessed = hsv_color_support(props)
    if stated or guessed:
        return True
    if stated is False or guessed is False:
        return False
    return None


def _build_reverse_rename(names: dict[str, str | None]) -> dict[str, str]:
    return {
        device: tg7100c
        for tg7100c, device in names.items()
        if device is not None and device != tg7100c
    }


class AigostarLight(AigostarEntity, LightEntity):
    """Aigostar smart bulb."""

    _attr_name = None  # Use device name as entity name
    _attr_min_color_temp_kelvin = KELVIN_WARM
    _attr_max_color_temp_kelvin = KELVIN_COOL

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
    ) -> None:
        super().__init__(coordinator, dev_data)

        self._is_on: bool = False
        self._brightness: int = 255
        self._color_temp_k: int = 4000
        self._color_mode: ColorMode = ColorMode.COLOR_TEMP
        self._hs_color: tuple[float, float] | None = None
        self._color_support: bool | None = None
        self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
        self._command_lock = asyncio.Lock()

        self._net_type = dev_data.raw_device.get("netType")
        self._reported: set[str] = set()
        self._names = light_property_names(self._reported, self._net_type)
        self._reverse_names = _build_reverse_rename(self._names)

        product_key = str(dev_data.raw_device.get("productKey") or "").strip()
        if product_key in COLOR_PRODUCT_KEYS:
            self._set_color_support(True)

        self._apply_initial_props(dev_data)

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
        """0 = warm 2700K, 100 = cool 6500K (clamped into 2700..6500K)."""
        clamped = max(0, min(100, v))
        pct = clamped / 100.0
        return round(KELVIN_WARM + pct * (KELVIN_COOL - KELVIN_WARM))

    @staticmethod
    def _kelvin_to_aigo(k: int) -> int:
        pct = (k - KELVIN_WARM) / (KELVIN_COOL - KELVIN_WARM)
        return max(0, min(100, round(pct * 100)))

    def _hsv_item(self, hs_color: tuple[float, float], ha_brightness: int) -> dict[str, int]:
        hue, saturation = hs_color
        return {
            HSV_KEY_HUE: max(0, min(AIGO_HUE_MAX, round(hue))),
            HSV_KEY_SATURATION: max(0, min(AIGO_SAT_MAX, round(saturation))),
            HSV_KEY_VALUE: self._ha_to_aigo_brightness(ha_brightness),
        }

    # ------------------------------------------------------------------
    # Colour capability
    # ------------------------------------------------------------------

    @property
    def _supports_hs(self) -> bool:
        return self._color_support is True

    def _set_color_support(self, supports_color: bool) -> None:
        if self._color_support == supports_color:
            return
        self._color_support = supports_color
        modes = {ColorMode.COLOR_TEMP}
        if supports_color:
            modes.add(ColorMode.HS)
        self._attr_supported_color_modes = modes
        _LOGGER.debug("Aigostar [%s] supported color modes: %s", self._iot_id[:8], modes)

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
    def color_mode(self) -> ColorMode:
        if (
            self._color_mode == ColorMode.HS
            and self._supports_hs
            and self._hs_color is not None
        ):
            return ColorMode.HS
        return ColorMode.COLOR_TEMP

    @property
    def color_temp_kelvin(self) -> int | None:
        """Only reported while the bulb is in white mode."""
        return self._color_temp_k if self.color_mode == ColorMode.COLOR_TEMP else None

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Only reported while the bulb is in colour mode."""
        return self._hs_color if self.color_mode == ColorMode.HS else None

    # ------------------------------------------------------------------
    # Coordinator updates
    # ------------------------------------------------------------------

    def _to_tg7100c_names(self, props: dict[str, Any]) -> dict[str, Any]:
        """Learn this light's identifiers from a snapshot and rename it to TG7100C."""
        if not self._reported.issuperset(props):
            self._reported.update(props)
            names = light_property_names(self._reported, self._net_type)
            if names != self._names:
                _LOGGER.debug("Aigostar [%s] property names: %s", self._iot_id[:8], names)
                self._names = names
                self._reverse_names = _build_reverse_rename(names)
        if not self._reverse_names:
            return props
        return {self._reverse_names.get(key, key): value for key, value in props.items()}

    def _apply_props(self, props: dict[str, Any]) -> None:
        props = self._to_tg7100c_names(props)

        if self._color_support is not True:
            support = detect_color_support(props)
            if support is not None:
                self._set_color_support(support)

        if PROP_SWITCH in props:
            is_on = to_bool(props[PROP_SWITCH])
            if is_on is not None:
                self._is_on = is_on

        hsv_value: float | None = None
        hsv = to_struct(props.get(PROP_HSV_COLOR))
        if hsv is not None:
            hue = to_number(hsv.get(HSV_KEY_HUE))
            saturation = to_number(hsv.get(HSV_KEY_SATURATION))
            if hue is not None and saturation is not None:
                self._hs_color = (
                    max(0.0, min(float(AIGO_HUE_MAX), hue)),
                    max(0.0, min(float(AIGO_SAT_MAX), saturation)),
                )
            hsv_value = to_number(hsv.get(HSV_KEY_VALUE))

        if PROP_LIGHT_MODE in props:
            mode = to_int(props[PROP_LIGHT_MODE])
            if mode is not None:
                self._color_mode = (
                    ColorMode.HS
                    if mode == LIGHT_MODE_COLOR
                    and self._supports_hs
                    and self._hs_color is not None
                    else ColorMode.COLOR_TEMP
                )

        if self.color_mode == ColorMode.HS and hsv_value is not None:
            self._brightness = self._aigo_to_ha_brightness(round(hsv_value))
        elif PROP_BRIGHTNESS in props:
            brightness = to_int(props[PROP_BRIGHTNESS])
            if brightness is not None:
                self._brightness = self._aigo_to_ha_brightness(brightness)

        if PROP_COLOR_TEMP in props:
            color_temp = to_int(props[PROP_COLOR_TEMP])
            if color_temp is not None:
                self._color_temp_k = self._aigo_to_kelvin(color_temp)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _async_send(self, items: dict[str, Any]) -> bool:
        """Send items built with the TG7100C names, renamed for this light."""
        payload: dict[str, Any] = {}
        for key, value in items.items():
            name = self._names.get(key, key)
            if name is not None:
                payload[name] = value
        if not payload:
            return True
        return await super()._async_send(payload)

    async def async_turn_on(self, **kwargs: Any) -> None:
        async with self._command_lock:
            await self._async_turn_on(**kwargs)

    async def _async_turn_on(self, **kwargs: Any) -> None:
        items: dict[str, Any] = {PROP_SWITCH: 1}
        requests: list[dict[str, Any]] = [items]
        new_brightness: int | None = None
        new_color_temp_k: int | None = None
        new_hs: tuple[float, float] | None = None

        if ATTR_BRIGHTNESS in kwargs:
            new_brightness = max(1, min(HA_BRIGHT_MAX, round(float(kwargs[ATTR_BRIGHTNESS]))))
        target_brightness = new_brightness if new_brightness is not None else self._brightness

        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            new_color_temp_k = max(
                KELVIN_WARM, min(KELVIN_COOL, round(float(kwargs[ATTR_COLOR_TEMP_KELVIN])))
            )
            items[PROP_COLOR_TEMP] = self._kelvin_to_aigo(new_color_temp_k)
            items[PROP_LIGHT_MODE] = LIGHT_MODE_WHITE
            if self.color_mode == ColorMode.HS:
                requests.insert(
                    0,
                    {
                        PROP_SWITCH: 1,
                        PROP_BRIGHTNESS: self._ha_to_aigo_brightness(target_brightness),
                    },
                )
            elif new_brightness is not None:
                items[PROP_BRIGHTNESS] = self._ha_to_aigo_brightness(new_brightness)

        elif ATTR_HS_COLOR in kwargs and self._supports_hs:
            hue, saturation = kwargs[ATTR_HS_COLOR]
            new_hs = (
                max(0.0, min(float(AIGO_HUE_MAX), float(hue))),
                max(0.0, min(float(AIGO_SAT_MAX), float(saturation))),
            )
            items[PROP_HSV_COLOR] = self._hsv_item(new_hs, target_brightness)
            items[PROP_LIGHT_MODE] = LIGHT_MODE_COLOR

        elif new_brightness is not None:
            if self.color_mode == ColorMode.HS and self._hs_color is not None:
                items[PROP_HSV_COLOR] = self._hsv_item(self._hs_color, new_brightness)
                items[PROP_LIGHT_MODE] = LIGHT_MODE_COLOR
            else:
                items[PROP_BRIGHTNESS] = self._ha_to_aigo_brightness(new_brightness)

        for index, request in enumerate(requests):
            try:
                sent = await self._async_send(request)
            except HomeAssistantError:
                if index > 0:
                    # Request 1 (LightSwitch=1 + Brightness) already succeeded on the bulb
                    self._is_on = True
                    self._brightness = target_brightness
                    self._color_mode = ColorMode.COLOR_TEMP
                    self.async_write_ha_state()
                raise
            if not sent:
                return

        self._is_on = True
        if new_brightness is not None:
            self._brightness = new_brightness
        if new_color_temp_k is not None:
            self._color_temp_k = new_color_temp_k
            self._color_mode = ColorMode.COLOR_TEMP
        if new_hs is not None:
            self._hs_color = new_hs
            self._color_mode = ColorMode.HS
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        async with self._command_lock:
            if not await self._async_send({PROP_SWITCH: 0}):
                return
            self._is_on = False
            self.async_write_ha_state()
