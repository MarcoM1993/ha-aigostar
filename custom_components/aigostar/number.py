"""Number platform for Aigostar: fan auto-off timer and air fryer settings."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    COMMAND_SHADOW_GRACE_SECONDS,
    DEVICE_TYPE_AIR_FRYER,
    DEVICE_TYPE_FAN,
    DOMAIN,
    FAN_COMMAND_GRACE_SECONDS,
    FAN_TIMER_MAX_HOURS,
    FRYER_MAX_DELAY,
    FRYER_MAX_FLIP_TIMER,
    FRYER_MAX_TEMP,
    FRYER_MAX_TIME,
    FRYER_MIN_TEMP,
    FRYER_MIN_TIME,
    FRYER_TEMP_STEP,
    PROP_FAN_TIMER,
    PROP_FRYER_DELAY,
    PROP_FRYER_FLIP_TIMER,
    PROP_FRYER_TEMP,
    PROP_FRYER_TIME,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_int
from .entity import AigostarEntity, async_setup_device_entities


@dataclass(frozen=True)
class AigostarNumberDescription:
    """One integer TSL property exposed as a number."""

    key: str  # unique_id suffix
    translation_key: str
    prop: str
    icon: str
    min_value: int
    max_value: int
    unit: str
    step: int = 1
    device_class: str | None = None
    mode: str = NumberMode.AUTO
    grace_seconds: float = COMMAND_SHADOW_GRACE_SECONDS
    # Clamp readings into min_value..max_value. False shows the value as the
    # device reports it, even outside the range. Commands are always clamped.
    clamp_readings: bool = True


NUMBERS: dict[str, tuple[AigostarNumberDescription, ...]] = {
    DEVICE_TYPE_FAN: (
        # Hours until the fan switches itself off (0 = no timer)
        AigostarNumberDescription(
            key="timer",
            translation_key="auto_off_timer",
            prop=PROP_FAN_TIMER,
            icon="mdi:timer-outline",
            min_value=0,
            max_value=FAN_TIMER_MAX_HOURS,
            unit=UnitOfTime.HOURS,
            mode=NumberMode.SLIDER,
            grace_seconds=FAN_COMMAND_GRACE_SECONDS,
        ),
    ),
    # The fryer's readings are not clamped: a clamped reading would show a
    # setting the fryer does not have (W=0 as 80 °C, T=0 as 1 min), and users
    # check these values before starting it remotely
    DEVICE_TYPE_AIR_FRYER: (
        AigostarNumberDescription(
            key="temperature",
            translation_key="cooking_temperature",
            prop=PROP_FRYER_TEMP,
            icon="mdi:thermometer",
            min_value=FRYER_MIN_TEMP,
            max_value=FRYER_MAX_TEMP,
            step=FRYER_TEMP_STEP,
            unit=UnitOfTemperature.CELSIUS,
            device_class=NumberDeviceClass.TEMPERATURE,
            clamp_readings=False,
        ),
        AigostarNumberDescription(
            key="cook_time",
            translation_key="cooking_time",
            prop=PROP_FRYER_TIME,
            icon="mdi:timer-outline",
            min_value=FRYER_MIN_TIME,
            max_value=FRYER_MAX_TIME,
            unit=UnitOfTime.MINUTES,
            device_class=NumberDeviceClass.DURATION,
            clamp_readings=False,
        ),
        # Flip reminder timer, minutes (0 presumably means no reminder)
        AigostarNumberDescription(
            key="flip_reminder",
            translation_key="flip_reminder",
            prop=PROP_FRYER_FLIP_TIMER,
            icon="mdi:rotate-3d-variant",
            min_value=0,
            max_value=FRYER_MAX_FLIP_TIMER,
            unit=UnitOfTime.MINUTES,
            device_class=NumberDeviceClass.DURATION,
            clamp_readings=False,
        ),
        # Delay before cooking starts, minutes (up to 16 h)
        AigostarNumberDescription(
            key="delay_start",
            translation_key="delay_start",
            prop=PROP_FRYER_DELAY,
            icon="mdi:timer-sand",
            min_value=0,
            max_value=FRYER_MAX_DELAY,
            unit=UnitOfTime.MINUTES,
            device_class=NumberDeviceClass.DURATION,
            mode=NumberMode.BOX,
            clamp_readings=False,
        ),
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AigostarCoordinator = hass.data[DOMAIN][entry.entry_id]

    async_setup_device_entities(
        hass,
        entry,
        coordinator,
        async_add_entities,
        "number",
        {
            device_type: tuple(description.key for description in descriptions)
            for device_type, descriptions in NUMBERS.items()
        },
        lambda dev_data: [
            AigostarPropertyNumber(coordinator, dev_data, description)
            for description in NUMBERS.get(dev_data.device_type, ())
        ],
    )


class AigostarPropertyNumber(AigostarEntity, NumberEntity):
    """An integer TSL property of an Aigostar device."""

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
        description: AigostarNumberDescription,
    ) -> None:
        super().__init__(coordinator, dev_data, unique_id_suffix=description.key)
        self._description = description
        self._attr_translation_key = description.translation_key
        self._attr_icon = description.icon
        self._attr_native_min_value = description.min_value
        self._attr_native_max_value = description.max_value
        self._attr_native_step = description.step
        self._attr_native_unit_of_measurement = description.unit
        self._attr_mode = description.mode
        if description.device_class is not None:
            self._attr_device_class = description.device_class
        self._command_grace_seconds = description.grace_seconds
        self._value: int | None = None
        self._apply_initial_props(dev_data)

    @property
    def native_value(self) -> int | None:
        return self._value

    def _clamp(self, value: int) -> int:
        return max(self._description.min_value, min(self._description.max_value, value))

    def _apply_props(self, props: dict[str, Any]) -> None:
        if self._description.prop in props:
            value = to_int(props[self._description.prop])
            if value is not None:
                if self._description.clamp_readings:
                    value = self._clamp(value)
                self._value = value

    async def async_set_native_value(self, value: float) -> None:
        description = self._description
        # Round to the nearest step counted from the minimum (80, 90, ... 200 °C)
        steps = round((value - description.min_value) / description.step)
        target = self._clamp(description.min_value + steps * description.step)
        if not await self._async_send({description.prop: target}):
            return
        self._value = target
        self.async_write_ha_state()
