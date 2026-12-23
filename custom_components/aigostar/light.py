"""
Light platform for Aigostar — multi-device support via DataUpdateCoordinator.

Supported TSL properties (TG7100C):
  - LightSwitch      bool    0/1
  - Brightness       int     1-100
  - ColorTemperature int     0-100  (0=warm 2700K, 100=cool 6500K)
  - LightMode        enum    0=white 1=color
  - HSVColor         struct  {Hue:0-360, Saturation:0-100, Value:1-100}  (RGBCCT only)
  - LightType        enum    0=C 1=CW 2=RGB 3=RGBC 4=RGBCW

Other lights (Bluetooth Mesh lights behind the Smart Mesh Gw, some Wi-Fi bulbs)
name the switch, brightness and colour temperature in lower camelCase:
powerstate, brightness, colorTemperature, with the same ranges. Each light
works out its own identifiers from what it reports (light_property_names), and
its state is read and its commands are built with the TG7100C names, which are
translated on the way in and out.

Colour support is decided per device and only ever grows. A bulb offers the HS
colour wheel once it reports LightType RGB, RGBC or RGBCW (even if it has only
ever been used in white mode) or a readable HSVColor. A product in
COLOR_PRODUCT_KEYS, whose TSL has colour but no LightType, offers it from the
start. Nothing takes it away again, so white-only bulbs keep a white-only UI
and colour bulbs keep colour.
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
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    AIGO_BRIGHT_MAX,
    AIGO_BRIGHT_MIN,
    AIGO_HUE_MAX,
    AIGO_SAT_MAX,
    COLOR_PRODUCT_KEYS,
    DEVICE_TYPE_LIGHT,
    DOMAIN,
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
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_bool, to_int, to_number, to_struct
from .entity import AigostarEntity, async_setup_device_entities

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AigostarCoordinator = hass.data[DOMAIN][entry.entry_id]
    # Fans and kettles used to get a light entity too: it is removed once
    # their properties prove what they are. Gateways used to get one as well;
    # they are now known from their metadata only, which proves nothing, so
    # their old light is no longer provided but stays in the registry.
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
    """Map each TG7100C identifier to the one this light uses (None: never sent).

    reported holds every identifier the light has reported so far. Each role
    takes the first of its candidates found there. A role not reported yet
    follows the light's switch: lower camelCase if the switch is powerstate,
    the TG7100C names otherwise. Until a switch is reported, a Bluetooth Mesh
    device (netType NET_BT) is taken for lower camelCase.

    HSVColor and LightMode keep their names: the mesh downlight's TSL uses
    them too. A lower-camelCase light only gets LightMode once it has reported
    it, though: a white-only one may lack it, and the cloud answers 5092
    "property not found" to a command carrying a property the device lacks.
    The lower-case "mode" is never used: on the downlight it starts scenes.
    """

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
    """Colour support as the bulb's own LightType states it, or None.

    RGB, RGBC and RGBCW can do colour; C and CW cannot. A missing LightType, or
    one that is not a known whole number (null, text, 1.5, a future value),
    states nothing and returns None.

    LightType 2-4 is taken as enough, without waiting for HSVColor: a colour
    bulb only ever used in white mode may not have HSVColor in its shadow.
    """
    if PROP_LIGHT_TYPE not in props:
        return None
    light_type = to_number(props[PROP_LIGHT_TYPE])
    if light_type is None or not light_type.is_integer() or int(light_type) not in LIGHT_TYPES:
        return None
    return int(light_type) in LIGHT_TYPES_WITH_COLOR


def hsv_color_support(props: dict[str, Any]) -> bool | None:
    """Guess from a property snapshot whether a bulb can do colour.

    A readable HSVColor (numeric Hue and Saturation) proves colour support; an
    HSVColor that is null or unparsable proves nothing either way. LightMode
    alone does not prove colour (white-only TG7100C bulbs expose it too), but a
    snapshot carrying LightMode, or switch and brightness, without HSVColor is a
    white-only bulb. Anything else is inconclusive and returns None.
    """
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
    """Decide from a property snapshot whether a bulb can do colour.

    LightType RGB/RGBC/RGBCW or a readable HSVColor is enough. LightType C or
    CW does not overrule a readable HSVColor: no colour bulb has been seen yet,
    and a wrong or default LightType must not take colour away from a bulb that
    proves it has it. The cost is a colour wheel that does nothing on a CW bulb
    whose shadow carries a readable HSVColor.

    The snapshot uses the TG7100C names: a lower-camelCase light's snapshot is
    renamed first (AigostarLight._to_tg7100c_names).
    """
    stated = light_type_color_support(props)
    guessed = hsv_color_support(props)
    if stated or guessed:
        return True
    if stated is False or guessed is False:
        return False
    return None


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
        self._hs_color: tuple[float, float] | None = None  # None until reported or set
        self._color_support: bool | None = None
        self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
        # Commands on this bulb run one at a time. Leaving colour mode takes two
        # requests a cloud round trip apart, and a switch-off or a colour sent in
        # between would be undone by the second one.
        self._command_lock = asyncio.Lock()

        self._net_type = dev_data.raw_device.get("netType")
        self._reported: set[str] = set()  # every identifier reported so far
        self._names = light_property_names(self._reported, self._net_type)

        # A product known to do colour gets it before it reports anything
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
        """0 = warm 2700K, 100 = cool 6500K."""
        pct = v / 100.0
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
        # COLOR_TEMP stays for every LightType, C (no CCT) and RGB/RGBC included:
        # no such bulb has been seen, and dropping it would change the entity of
        # existing users (scenes and automations that set a colour temperature)
        # on the strength of a TSL label alone.
        modes = {ColorMode.COLOR_TEMP}
        if supports_color:
            modes.add(ColorMode.HS)
        self._attr_supported_color_modes = modes
        _LOGGER.debug("Aigostar [%s] supported color modes: %s", self._iot_id, modes)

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
        if self._color_mode == ColorMode.HS and self._supports_hs:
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
                _LOGGER.debug("Aigostar [%s] property names: %s", self._iot_id, names)
                self._names = names
        renamed = {
            device: tg7100c
            for tg7100c, device in self._names.items()
            if device is not None and device != tg7100c
        }
        return {renamed.get(key, key): value for key, value in props.items()}

    def _apply_props(self, props: dict[str, Any]) -> None:
        props = self._to_tg7100c_names(props)

        # Never downgrade a bulb that already proved it can do colour.
        if self._color_support is not True:
            support = detect_color_support(props)
            if support is not None:
                self._set_color_support(support)

        if PROP_SWITCH in props:
            is_on = to_bool(props[PROP_SWITCH])
            if is_on is not None:
                self._is_on = is_on

        # Follow the reported mode only when the key is really there: a partial
        # response must not silently push the bulb back into white mode.
        if PROP_LIGHT_MODE in props:
            mode = to_int(props[PROP_LIGHT_MODE])
            if mode is not None:
                self._color_mode = (
                    ColorMode.HS
                    if mode == LIGHT_MODE_COLOR and self._supports_hs
                    else ColorMode.COLOR_TEMP
                )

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

        # In colour mode the bulb's brightness is HSVColor.Value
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
            # Only properties this light lacks (a lone LightMode): nothing to send
            return True
        return await super()._async_send(payload)

    async def async_turn_on(self, **kwargs: Any) -> None:
        # The payload is built under the lock too: it depends on the colour mode
        # and brightness the previous command leaves behind.
        async with self._command_lock:
            await self._async_turn_on(**kwargs)

    async def _async_turn_on(self, **kwargs: Any) -> None:
        items: dict[str, Any] = {PROP_SWITCH: 1}
        # Sent in order; the first one that fails stops the rest
        requests: list[dict[str, Any]] = [items]
        new_brightness: int | None = None
        new_color_temp_k: int | None = None
        new_hs: tuple[float, float] | None = None

        if ATTR_BRIGHTNESS in kwargs:
            new_brightness = int(kwargs[ATTR_BRIGHTNESS])
        target_brightness = new_brightness if new_brightness is not None else self._brightness

        # The bulb holds a single LightMode, so colour temperature and colour
        # are mutually exclusive (HA never sends both in one call).
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            new_color_temp_k = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            items[PROP_COLOR_TEMP] = self._kelvin_to_aigo(new_color_temp_k)
            items[PROP_LIGHT_MODE] = LIGHT_MODE_WHITE
            if self.color_mode == ColorMode.HS:
                # Leaving colour mode: white mode has its own Brightness, so send
                # the requested one or carry over the brightness HA is showing.
                # Colour firmware was reported to drop properties when several
                # share a request; split off only Brightness, keeping the
                # request shapes tested on RGBCCT bulbs in #22.
                #
                # Brightness goes first, the order the report came from: that
                # fork sends Brightness before LightMode and says writing
                # Brightness switches the bulb to white. The bulb then comes on
                # (or turns white) at the right brightness, and only the colour
                # temperature changes a round trip later. Sent second, it would
                # leave the bulb at its previous white brightness, possibly
                # full, for that round trip. Not yet checked on hardware.
                requests.insert(
                    0,
                    {
                        PROP_SWITCH: 1,
                        PROP_BRIGHTNESS: self._ha_to_aigo_brightness(target_brightness),
                    },
                )
            elif new_brightness is not None:
                # Already white, or a white-only bulb: one request, as sent
                # since v1.0.0
                items[PROP_BRIGHTNESS] = self._ha_to_aigo_brightness(new_brightness)

        elif ATTR_HS_COLOR in kwargs and self._supports_hs:
            hue, saturation = kwargs[ATTR_HS_COLOR]
            new_hs = (float(hue), float(saturation))
            items[PROP_HSV_COLOR] = self._hsv_item(new_hs, target_brightness)
            items[PROP_LIGHT_MODE] = LIGHT_MODE_COLOR

        elif new_brightness is not None:
            if self.color_mode == ColorMode.HS and self._hs_color is not None:
                # In colour mode brightness is the V of HSVColor
                items[PROP_HSV_COLOR] = self._hsv_item(self._hs_color, new_brightness)
                items[PROP_LIGHT_MODE] = LIGHT_MODE_COLOR
            else:
                items[PROP_BRIGHTNESS] = self._ha_to_aigo_brightness(new_brightness)

        for request in requests:
            if not await self._async_send(request):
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
