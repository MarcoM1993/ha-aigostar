"""Sensor platform for Aigostar: air fryer status, error and alerts.

Every sensor is an enum with translated states:
  - status      K  standby / setting / running, "other" for any other code
  - error       E  ok / ntc_open / ntc_short, "other" for any other code
  - flip_food   Z  idle / flip
  - lid         G  closed / open

Status and error carry the raw code in the "code" attribute. A value that is
not a number (garbage) keeps the last state.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DEVICE_TYPE_AIR_FRYER,
    DOMAIN,
    FRYER_ERROR_OTHER,
    FRYER_ERRORS,
    FRYER_STATE_OTHER,
    FRYER_STATES,
    PROP_FRYER_ERROR,
    PROP_FRYER_FLIP_ALERT,
    PROP_FRYER_LID,
    PROP_FRYER_POWER,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_bool, to_int
from .entity import AigostarEntity, async_setup_device_entities

ATTR_CODE = "code"


def _enum_state(states: dict[int, str], other: str) -> Callable[[Any], str | None]:
    """Map an enum code to its state; a code the TSL does not list gives `other`."""

    def parse(raw: Any) -> str | None:
        code = to_int(raw)
        return None if code is None else states.get(code, other)

    return parse


def _flag_state(off: str, on: str) -> Callable[[Any], str | None]:
    """Map a bool property to one of two states."""

    def parse(raw: Any) -> str | None:
        value = to_bool(raw)
        return None if value is None else (on if value else off)

    return parse


@dataclass(frozen=True)
class AigostarSensorDescription:
    """One enum or bool TSL property exposed as an enum sensor."""

    key: str  # unique_id suffix
    translation_key: str
    prop: str
    icon: str
    options: tuple[str, ...]
    parse: Callable[[Any], str | None]
    entity_category: EntityCategory | None = None
    code_attribute: bool = False  # expose the raw value as the "code" attribute


SENSORS: dict[str, tuple[AigostarSensorDescription, ...]] = {
    DEVICE_TYPE_AIR_FRYER: (
        AigostarSensorDescription(
            key="status",
            translation_key="fryer_status",
            prop=PROP_FRYER_POWER,
            icon="mdi:state-machine",
            options=(*FRYER_STATES.values(), FRYER_STATE_OTHER),
            parse=_enum_state(FRYER_STATES, FRYER_STATE_OTHER),
            code_attribute=True,
        ),
        AigostarSensorDescription(
            key="error",
            translation_key="fryer_error",
            prop=PROP_FRYER_ERROR,
            icon="mdi:alert-circle-outline",
            options=(*FRYER_ERRORS.values(), FRYER_ERROR_OTHER),
            parse=_enum_state(FRYER_ERRORS, FRYER_ERROR_OTHER),
            entity_category=EntityCategory.DIAGNOSTIC,
            code_attribute=True,
        ),
        AigostarSensorDescription(
            key="flip_food",
            translation_key="flip_food",
            prop=PROP_FRYER_FLIP_ALERT,
            icon="mdi:rotate-3d-variant",
            options=("idle", "flip"),
            parse=_flag_state("idle", "flip"),
        ),
        AigostarSensorDescription(
            key="lid",
            translation_key="lid",
            prop=PROP_FRYER_LID,
            icon="mdi:tray-arrow-up",
            options=("closed", "open"),
            parse=_flag_state("closed", "open"),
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
        "sensor",
        {
            device_type: tuple(description.key for description in descriptions)
            for device_type, descriptions in SENSORS.items()
        },
        lambda dev_data: [
            AigostarPropertySensor(coordinator, dev_data, description)
            for description in SENSORS.get(dev_data.device_type, ())
        ],
    )


class AigostarPropertySensor(AigostarEntity, SensorEntity):
    """A read-only enum or bool TSL property of an Aigostar device."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
        description: AigostarSensorDescription,
    ) -> None:
        super().__init__(coordinator, dev_data, unique_id_suffix=description.key)
        self._description = description
        self._attr_translation_key = description.translation_key
        self._attr_icon = description.icon
        self._attr_options = list(description.options)
        if description.entity_category is not None:
            self._attr_entity_category = description.entity_category
        self._state: str | None = None
        self._code: int | None = None
        self._apply_initial_props(dev_data)

    @property
    def native_value(self) -> str | None:
        return self._state

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self._description.code_attribute:
            return None
        return {ATTR_CODE: self._code}

    def _apply_props(self, props: dict[str, Any]) -> None:
        if self._description.prop not in props:
            return
        raw = props[self._description.prop]
        state = self._description.parse(raw)
        if state is not None:
            self._state = state
            self._code = to_int(raw)
