"""Select platform for Aigostar: the air fryer's cooking program."""
from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DEVICE_TYPE_AIR_FRYER, DOMAIN, FRYER_PROGRAMS, PROP_FRYER_PROGRAM
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import to_int
from .entity import AigostarEntity, async_setup_device_entities

PROGRAM_SUFFIX = "program"
PROGRAM_CODES = {option: code for code, option in FRYER_PROGRAMS.items()}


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
        "select",
        {DEVICE_TYPE_AIR_FRYER: (PROGRAM_SUFFIX,)},
        lambda dev_data: [AigostarFryerProgram(coordinator, dev_data)],
    )


class AigostarFryerProgram(AigostarEntity, SelectEntity):
    """Cooking program of an Aigostar air fryer (TSL property M)."""

    _attr_translation_key = "program"
    _attr_icon = "mdi:food-drumstick-outline"
    _attr_options = list(FRYER_PROGRAMS.values())

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
    ) -> None:
        super().__init__(coordinator, dev_data, unique_id_suffix=PROGRAM_SUFFIX)
        self._option: str | None = None
        self._apply_initial_props(dev_data)

    @property
    def current_option(self) -> str | None:
        return self._option

    def _apply_props(self, props: dict[str, Any]) -> None:
        if PROP_FRYER_PROGRAM in props:
            code = to_int(props[PROP_FRYER_PROGRAM])
            # A code the TSL does not list shows as unknown (the current
            # option must be one of the options); garbage keeps the last one
            if code is not None:
                self._option = FRYER_PROGRAMS.get(code)

    async def async_select_option(self, option: str) -> None:
        code = PROGRAM_CODES.get(option)
        if code is None:
            raise ServiceValidationError(
                f"Unsupported program {option!r}, use one of {self._attr_options}"
            )
        if not await self._async_send({PROP_FRYER_PROGRAM: code}):
            return
        self._option = option
        self.async_write_ha_state()
