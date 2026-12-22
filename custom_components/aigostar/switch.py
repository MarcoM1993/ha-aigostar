"""Switch platform for Aigostar: on/off TSL properties of non-light devices."""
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
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_KETTLE,
    DOMAIN,
    FAN_COMMAND_GRACE_SECONDS,
    PROP_FAN_BUZZER,
    PROP_KETTLE_KEEP_WARM,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_bool
from .entity import AigostarEntity, async_setup_device_entities


@dataclass(frozen=True)
class AigostarSwitchDescription:
    """One boolean TSL property exposed as a switch."""

    key: str  # unique_id suffix
    translation_key: str
    prop: str
    icon: str
    entity_category: EntityCategory | None = None
    grace_seconds: float = COMMAND_SHADOW_GRACE_SECONDS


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
        if self._description.prop in props:
            value = to_bool(props[self._description.prop])
            if value is not None:
                self._is_on = value

    async def _async_set(self, value: bool) -> None:
        if not await self._async_send({self._description.prop: 1 if value else 0}):
            return
        self._is_on = value
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)
