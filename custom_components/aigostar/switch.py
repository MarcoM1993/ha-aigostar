"""Switch platform for Aigostar: on/off TSL properties of non-light devices.

The air fryer's cooking switch drives the power enum K: on sends 2 (running),
off sends 0 (standby), and it shows on only while K is 2. K=1 ("setting") is
not cooking, so it shows as off.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    COMMAND_SHADOW_GRACE_SECONDS,
    DEVICE_TYPE_AIR_FRYER,
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_KETTLE,
    DOMAIN,
    FAN_COMMAND_GRACE_SECONDS,
    FRYER_COOKING_SUFFIX,
    FRYER_POWER_RUNNING,
    FRYER_POWER_STANDBY,
    PROP_FAN_BUZZER,
    PROP_FRYER_POWER,
    PROP_KETTLE_KEEP_WARM,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_bool, to_int
from .entity import AigostarEntity, async_setup_device_entities


@dataclass(frozen=True)
class AigostarSwitchDescription:
    """One boolean (or enum) TSL property exposed as a switch."""

    key: str  # unique_id suffix
    translation_key: str
    prop: str
    icon: str
    entity_category: EntityCategory | None = None
    grace_seconds: float = COMMAND_SHADOW_GRACE_SECONDS
    # For an enum property: the value that means on (any other value is off),
    # sent by turn_on, and the value turn_off sends. None reads the property
    # as a bool and sends 1/0.
    on_value: int | None = None
    off_value: int = 0


SWITCHES: dict[str, tuple[AigostarSwitchDescription, ...]] = {
    DEVICE_TYPE_KETTLE: (
        AigostarSwitchDescription(
            key="keepwarm_switch",
            translation_key="keep_warm",
            prop=PROP_KETTLE_KEEP_WARM,
            icon="mdi:thermometer-plus",
        ),
    ),
    DEVICE_TYPE_FAN: (
        AigostarSwitchDescription(
            key="buzzer",
            translation_key="key_beep",
            prop=PROP_FAN_BUZZER,
            icon="mdi:volume-high",
            entity_category=EntityCategory.CONFIG,
            grace_seconds=FAN_COMMAND_GRACE_SECONDS,
        ),
    ),
    DEVICE_TYPE_AIR_FRYER: (
        # Turning it on starts the heating element with the program,
        # temperature and time the fryer currently has
        AigostarSwitchDescription(
            key=FRYER_COOKING_SUFFIX,
            translation_key="cooking",
            prop=PROP_FRYER_POWER,
            icon="mdi:pot-steam-outline",
            on_value=FRYER_POWER_RUNNING,
            off_value=FRYER_POWER_STANDBY,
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
        "switch",
        {
            device_type: tuple(description.key for description in descriptions)
            for device_type, descriptions in SWITCHES.items()
        },
        lambda dev_data: [
            AigostarPropertySwitch(coordinator, dev_data, description)
            for description in SWITCHES.get(dev_data.device_type, ())
        ],
    )


class AigostarPropertySwitch(AigostarEntity, SwitchEntity):
    """A boolean TSL property of an Aigostar device."""

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
        description: AigostarSwitchDescription,
    ) -> None:
        super().__init__(coordinator, dev_data, unique_id_suffix=description.key)
        self._description = description
        self._attr_translation_key = description.translation_key
        self._attr_icon = description.icon
        if description.entity_category is not None:
            self._attr_entity_category = description.entity_category
        self._command_grace_seconds = description.grace_seconds
        self._is_on: bool | None = None
        self._apply_initial_props(dev_data)

    @property
    def is_on(self) -> bool | None:
        return self._is_on

    def _apply_props(self, props: dict[str, Any]) -> None:
        if self._description.prop not in props:
            return
        raw = props[self._description.prop]
        if self._description.on_value is None:
            value = to_bool(raw)
        else:
            number = to_int(raw)
            value = None if number is None else number == self._description.on_value
        if value is not None:
            self._is_on = value

    async def _async_set(self, value: bool) -> None:
        description = self._description
        if description.on_value is None:
            command = 1 if value else 0
        else:
            command = description.on_value if value else description.off_value
        if not await self._async_send({description.prop: command}):
            return
        self._is_on = value
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)
