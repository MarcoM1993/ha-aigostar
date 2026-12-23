"""Minimal Home Assistant stubs so the unit tests run without HA installed.

Import this module before anything from custom_components.aigostar.
"""
from __future__ import annotations

from enum import IntFlag
import sys
from types import MappingProxyType
import types


def install_ha_stubs() -> None:
    """Install the stub modules into sys.modules (idempotent)."""
    if "homeassistant" in sys.modules:
        return

    ha = types.ModuleType("homeassistant")
    ha_const = types.ModuleType("homeassistant.const")
    ha_config_entries = types.ModuleType("homeassistant.config_entries")
    ha_core = types.ModuleType("homeassistant.core")
    ha_exceptions = types.ModuleType("homeassistant.exceptions")
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_dev_reg = types.ModuleType("homeassistant.helpers.device_registry")
    ha_ent_reg = types.ModuleType("homeassistant.helpers.entity_registry")
    ha_ent_plat = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_coord = types.ModuleType("homeassistant.helpers.update_coordinator")
    ha_util = types.ModuleType("homeassistant.util")
    ha_percentage = types.ModuleType("homeassistant.util.percentage")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_light = types.ModuleType("homeassistant.components.light")
    ha_fan = types.ModuleType("homeassistant.components.fan")
    ha_number = types.ModuleType("homeassistant.components.number")
    ha_select = types.ModuleType("homeassistant.components.select")
    ha_sensor = types.ModuleType("homeassistant.components.sensor")
    ha_switch = types.ModuleType("homeassistant.components.switch")
    ha_water_heater = types.ModuleType("homeassistant.components.water_heater")
    ha_flow = types.ModuleType("homeassistant.data_entry_flow")

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    class ConfigEntry:
        def __init__(
            self,
            entry_id: str = "entry1",
            data: dict | None = None,
            title: str = "Aigostar",
        ) -> None:
            self.entry_id = entry_id
            self.data = data or {}
            self.title = title
            self._unloads = []

        def async_on_unload(self, func):
            self._unloads.append(func)
            return func

    class ConfigFlow:
        """Records what a flow step returns, as plain dicts."""

        def __init_subclass__(cls, domain: str | None = None, **kwargs) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def async_show_form(
            self, *, step_id, data_schema=None, errors=None, description_placeholders=None
        ):
            return {
                "type": "form",
                "step_id": step_id,
                "errors": errors or {},
                "description_placeholders": description_placeholders,
            }

        def async_create_entry(self, *, title, data):
            return {"type": "create_entry", "title": title, "data": data}

        async def async_set_unique_id(self, unique_id):
            self.unique_id = unique_id

        def _abort_if_unique_id_configured(self) -> None:
            pass

    class ServiceRegistry:
        def __init__(self) -> None:
            self._services: dict[tuple[str, str], object] = {}

        def has_service(self, domain: str, service: str) -> bool:
            return (domain, service) in self._services

        def async_register(self, domain: str, service: str, handler) -> None:
            self._services[(domain, service)] = handler

        def async_remove(self, domain: str, service: str) -> None:
            self._services.pop((domain, service), None)

        async def async_call(self, domain: str, service: str) -> None:
            handler = self._services[(domain, service)]
            await handler(ServiceCall())

    class ConfigEntriesManager:
        def __init__(self) -> None:
            self.forwarded_platforms: list[str] = []
            self.entry_updates = 0

        def async_update_entry(self, entry, *, data=None) -> bool:
            """Like Home Assistant: the new data replaces the old, read-only."""
            if data is None or dict(data) == dict(entry.data):
                return False
            entry.data = MappingProxyType(dict(data))
            self.entry_updates += 1
            return True

        async def async_forward_entry_setups(self, entry, platforms) -> None:
            self.forwarded_platforms = list(platforms)

        async def async_unload_platforms(self, entry, platforms) -> bool:
            return True

    class HomeAssistant:
        def __init__(self) -> None:
            self.data = {}
            self.services = ServiceRegistry()
            self.config_entries = ConfigEntriesManager()

        async def async_add_executor_job(self, func, *args):
            return func(*args)

    def callback(func):
        return func

    class ServiceCall:
        pass

    class ConfigEntryNotReady(Exception):
        pass

    class ConfigEntryAuthFailed(Exception):
        pass

    class HomeAssistantError(Exception):
        pass

    class ServiceValidationError(HomeAssistantError):
        pass

    class UnitOfTemperature:
        CELSIUS = "°C"

    class UnitOfTime:
        HOURS = "h"
        MINUTES = "min"

    class EntityCategory:
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    ha_const.ATTR_TEMPERATURE = "temperature"
    ha_const.PRECISION_WHOLE = 1.0
    ha_const.STATE_OFF = "off"
    ha_const.STATE_ON = "on"
    ha_const.UnitOfTemperature = UnitOfTemperature
    ha_const.UnitOfTime = UnitOfTime
    ha_const.EntityCategory = EntityCategory

    # ------------------------------------------------------------------
    # Registries
    # ------------------------------------------------------------------

    class EntityRegistry:
        def __init__(self) -> None:
            self.entities: dict[tuple[str, str, str], str] = {}

        def add(self, domain: str, platform: str, unique_id: str) -> str:
            entity_id = f"{domain}.{unique_id}"
            self.entities[(domain, platform, unique_id)] = entity_id
            return entity_id

        def async_get_entity_id(self, domain, platform, unique_id):
            return self.entities.get((domain, platform, unique_id))

        def async_remove(self, entity_id) -> None:
            for key, value in list(self.entities.items()):
                if value == entity_id:
                    del self.entities[key]

    def async_get_entity_registry(hass):
        if not hasattr(hass, "entity_registry"):
            hass.entity_registry = EntityRegistry()
        return hass.entity_registry

    class DeviceInfo(dict):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)

    # ------------------------------------------------------------------
    # Coordinator
    # ------------------------------------------------------------------

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator:
        def __class_getitem__(cls, item):
            return cls

        def __init__(
            self,
            hass,
            logger,
            *,
            name,
            update_interval=None,
            config_entry=None,
        ) -> None:
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.config_entry = config_entry
            self.data = None
            self.last_update_success = True
            self._listeners = []

        def async_add_listener(self, update_callback):
            self._listeners.append(update_callback)

            def _remove():
                if update_callback in self._listeners:
                    self._listeners.remove(update_callback)

            return _remove

        async def async_config_entry_first_refresh(self):
            await self.async_refresh()

        async def async_refresh(self):
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
            except UpdateFailed:
                self.last_update_success = False
                raise
            for listener in list(self._listeners):
                listener()

    class CoordinatorEntity:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator) -> None:
            self.coordinator = coordinator
            self.written_states = 0

        @property
        def available(self) -> bool:
            return self.coordinator.last_update_success

        def async_write_ha_state(self) -> None:
            self.written_states += 1

    # ------------------------------------------------------------------
    # Platforms
    # ------------------------------------------------------------------

    class ColorMode:
        COLOR_TEMP = "color_temp"
        HS = "hs"

    class LightEntity:
        pass

    class FanEntityFeature(IntFlag):
        SET_SPEED = 1
        OSCILLATE = 2
        DIRECTION = 4
        PRESET_MODE = 8
        TURN_OFF = 16
        TURN_ON = 32

    class FanEntity:
        pass

    class NumberMode:
        AUTO = "auto"
        BOX = "box"
        SLIDER = "slider"

    class NumberDeviceClass:
        DURATION = "duration"
        TEMPERATURE = "temperature"

    class NumberEntity:
        pass

    class SelectEntity:
        pass

    class SensorDeviceClass:
        ENUM = "enum"

    class SensorEntity:
        pass

    class SwitchEntity:
        pass

    class WaterHeaterEntityFeature(IntFlag):
        TARGET_TEMPERATURE = 1
        OPERATION_MODE = 2
        AWAY_MODE = 4
        ON_OFF = 8

    class WaterHeaterEntity:
        """Mirrors HA 2026.11+, where temperatures use the native_* names."""

        _attr_native_current_temperature = None
        _attr_native_target_temperature = None

        @property
        def native_current_temperature(self):
            return self._attr_native_current_temperature

        @property
        def native_target_temperature(self):
            return self._attr_native_target_temperature

    def ordered_list_item_to_percentage(ordered_list, item):
        return ((ordered_list.index(item) + 1) * 100) // len(ordered_list)

    def percentage_to_ordered_list_item(ordered_list, percentage):
        list_len = len(ordered_list)
        if not list_len:
            raise ValueError("The ordered list is empty")
        for offset, speed in enumerate(ordered_list):
            if percentage <= ((offset + 1) * 100) // list_len:
                return speed
        return ordered_list[-1]

    # ------------------------------------------------------------------
    # Wiring
    # ------------------------------------------------------------------

    ha_config_entries.ConfigEntry = ConfigEntry
    ha_config_entries.ConfigFlow = ConfigFlow
    ha_core.HomeAssistant = HomeAssistant
    ha_core.ServiceCall = ServiceCall
    ha_core.callback = callback
    ha_exceptions.ConfigEntryNotReady = ConfigEntryNotReady
    ha_exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    ha_exceptions.HomeAssistantError = HomeAssistantError
    ha_exceptions.ServiceValidationError = ServiceValidationError
    ha_dev_reg.DeviceInfo = DeviceInfo
    ha_ent_reg.async_get = async_get_entity_registry
    ha_ent_plat.AddEntitiesCallback = object
    ha_coord.DataUpdateCoordinator = DataUpdateCoordinator
    ha_coord.CoordinatorEntity = CoordinatorEntity
    ha_coord.UpdateFailed = UpdateFailed
    ha_percentage.ordered_list_item_to_percentage = ordered_list_item_to_percentage
    ha_percentage.percentage_to_ordered_list_item = percentage_to_ordered_list_item
    ha_light.ATTR_BRIGHTNESS = "brightness"
    ha_light.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"
    ha_light.ATTR_HS_COLOR = "hs_color"
    ha_light.ColorMode = ColorMode
    ha_light.LightEntity = LightEntity
    ha_fan.FanEntity = FanEntity
    ha_fan.FanEntityFeature = FanEntityFeature
    ha_number.NumberDeviceClass = NumberDeviceClass
    ha_number.NumberEntity = NumberEntity
    ha_number.NumberMode = NumberMode
    ha_select.SelectEntity = SelectEntity
    ha_sensor.SensorDeviceClass = SensorDeviceClass
    ha_sensor.SensorEntity = SensorEntity
    ha_switch.SwitchEntity = SwitchEntity
    ha_water_heater.STATE_ELECTRIC = "electric"
    ha_water_heater.WaterHeaterEntity = WaterHeaterEntity
    ha_water_heater.WaterHeaterEntityFeature = WaterHeaterEntityFeature
    ha_flow.FlowResult = dict

    ha_helpers.entity_registry = ha_ent_reg
    ha_util.percentage = ha_percentage

    for name, mod in {
        "homeassistant": ha,
        "homeassistant.const": ha_const,
        "homeassistant.config_entries": ha_config_entries,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exceptions,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.device_registry": ha_dev_reg,
        "homeassistant.helpers.entity_registry": ha_ent_reg,
        "homeassistant.helpers.entity_platform": ha_ent_plat,
        "homeassistant.helpers.update_coordinator": ha_coord,
        "homeassistant.util": ha_util,
        "homeassistant.util.percentage": ha_percentage,
        "homeassistant.components": ha_comp,
        "homeassistant.components.light": ha_light,
        "homeassistant.components.fan": ha_fan,
        "homeassistant.components.number": ha_number,
        "homeassistant.components.select": ha_select,
        "homeassistant.components.sensor": ha_sensor,
        "homeassistant.components.switch": ha_switch,
        "homeassistant.components.water_heater": ha_water_heater,
        "homeassistant.data_entry_flow": ha_flow,
    }.items():
        sys.modules[name] = mod

    try:
        import voluptuous  # noqa: F401
    except ImportError:
        vol = types.ModuleType("voluptuous")
        vol.Schema = lambda schema, *args, **kwargs: schema
        vol.Required = lambda key, *args, **kwargs: key
        vol.Optional = lambda key, *args, **kwargs: key
        sys.modules["voluptuous"] = vol


install_ha_stubs()
