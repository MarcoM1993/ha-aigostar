"""High-fidelity Home Assistant stubs so the unit tests run without HA installed.

Import this module before anything from custom_components.aigostar.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntFlag
import sys
from types import MappingProxyType
import types
from typing import Any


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
    ha_aiohttp = types.ModuleType("homeassistant.helpers.aiohttp_client")
    ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
    ha_typing = types.ModuleType("homeassistant.helpers.typing")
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

    _UNSET = object()

    class AbortFlow(Exception):
        def __init__(self, reason: str) -> None:
            self.reason = reason
            super().__init__(f"Flow aborted: {reason}")

    class ConfigEntryNotReady(Exception):
        pass

    class ConfigEntryAuthFailed(Exception):
        pass

    class HomeAssistantError(Exception):
        pass

    class ServiceValidationError(HomeAssistantError):
        pass

    # ------------------------------------------------------------------
    # Core & Config Entries
    # ------------------------------------------------------------------

    class ConfigEntry:
        def __class_getitem__(cls, item):
            return cls

        def __init__(
            self,
            entry_id: str = "entry1",
            data: dict | None = None,
            title: str = "Aigostar",
            *,
            domain: str = "aigostar",
            version: int = 6,
            unique_id: str | None = None,
        ) -> None:
            self.entry_id = entry_id
            self.domain = domain
            self.version = version
            self.unique_id = unique_id
            self.data = MappingProxyType(dict(data or {}))
            self.title = title
            self.runtime_data: Any = None
            self.reauth_started = 0
            self._unloads: list[Any] = []

        def async_on_unload(self, func):
            self._unloads.append(func)
            return func

        def async_start_reauth(self, hass) -> None:
            self.reauth_started += 1

        async def async_run_unloads(self) -> None:
            import inspect

            while self._unloads:
                cb = self._unloads.pop()
                res = cb()
                if inspect.isawaitable(res):
                    await res

    class ConfigFlow:
        """Records what a flow step returns, mirroring HA ConfigFlow helpers."""

        domain: str | None = None

        def __init_subclass__(cls, domain: str | None = None, **kwargs) -> None:
            super().__init_subclass__(**kwargs)
            if domain is not None:
                cls.domain = domain

        def _ensure_context(self) -> dict[str, Any]:
            if not hasattr(self, "context") or self.context is None:
                self.context = {}
            return self.context

        def _async_current_entries(self) -> list[ConfigEntry]:
            if not hasattr(self, "hass") or self.hass is None:
                return []
            return self.hass.config_entries.async_entries(self.domain)

        def _get_reauth_entry(self) -> ConfigEntry:
            ctx = self._ensure_context()
            if "entry" in ctx:
                return ctx["entry"]
            entry = self.hass.config_entries.async_get_entry(ctx["entry_id"])
            assert entry is not None, f"Unknown reauth entry {ctx['entry_id']}"
            return entry

        def async_show_form(
            self, *, step_id, data_schema=None, errors=None, description_placeholders=None
        ):
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders,
            }

        def async_create_entry(self, *, title, data):
            return {"type": "create_entry", "title": title, "data": data}

        def async_abort(self, *, reason: str):
            return {"type": "abort", "reason": reason}

        async def async_set_unique_id(self, unique_id: str | None = None, *, raise_on_progress: bool = True):
            self.unique_id = unique_id

        def _abort_if_unique_id_configured(self) -> None:
            if not getattr(self, "unique_id", None):
                return
            for entry in self._async_current_entries():
                if entry.unique_id == self.unique_id:
                    raise AbortFlow("already_configured")

        def async_update_reload_and_abort(
            self,
            entry: ConfigEntry,
            *,
            unique_id: Any = _UNSET,
            title: Any = _UNSET,
            data: MappingProxyType | dict | None = None,
            data_updates: dict | None = None,
            reason: str = "reauth_successful",
        ):
            new_data = dict(data) if data is not None else dict(entry.data)
            if data_updates is not None:
                new_data.update(data_updates)
            kwargs: dict[str, Any] = {"data": new_data}
            if unique_id is not _UNSET:
                kwargs["unique_id"] = unique_id
            if title is not _UNSET:
                kwargs["title"] = title
            self.hass.config_entries.async_update_entry(entry, **kwargs)
            self.hass.config_entries.reloads.append(entry.entry_id)
            return {"type": "abort", "reason": reason}


    class ServiceCall:
        def __init__(self, data: dict[str, Any] | None = None) -> None:
            self.data = data or {}

    class ServiceRegistry:
        def __init__(self) -> None:
            self._services: dict[tuple[str, str], tuple[Any, Any]] = {}

        def has_service(self, domain: str, service: str) -> bool:
            return (domain, service) in self._services

        def async_register(self, domain: str, service: str, handler, schema=None) -> None:
            self._services[(domain, service)] = (handler, schema)

        def async_remove(self, domain: str, service: str) -> None:
            self._services.pop((domain, service), None)

        async def async_call(
            self, domain: str, service: str, service_data: dict[str, Any] | None = None
        ) -> None:
            handler, schema = self._services[(domain, service)]
            payload = dict(service_data or {})
            if callable(schema):
                payload = schema(payload)
            await handler(ServiceCall(payload))

    class ConfigEntriesManager:
        def __init__(self) -> None:
            self.forwarded_platforms: list[str] = []
            self.entry_updates = 0
            self.reloads: list[str] = []
            self._entries: dict[str, ConfigEntry] = {}

        def async_add(self, entry: ConfigEntry) -> None:
            self._entries[entry.entry_id] = entry

        def async_remove_entry(self, entry_id: str) -> None:
            self._entries.pop(entry_id, None)

        def async_get_entry(self, entry_id: str) -> ConfigEntry | None:
            if not self._entries:
                # If test never registered entries explicitly, return None only when removed
                return None
            return self._entries.get(entry_id)

        def async_entries(self, domain: str | None = None) -> list[ConfigEntry]:
            if domain is None:
                return list(self._entries.values())
            return [e for e in self._entries.values() if e.domain == domain]

        def async_update_entry(
            self,
            entry: ConfigEntry,
            *,
            data: dict | None = None,
            unique_id: Any = _UNSET,
            title: Any = _UNSET,
            version: int | None = None,
        ) -> bool:
            self._entries.setdefault(entry.entry_id, entry)
            changed = False
            if data is not None and dict(data) != dict(entry.data):
                entry.data = MappingProxyType(dict(data))
                changed = True
            if unique_id is not _UNSET and unique_id != entry.unique_id:
                entry.unique_id = unique_id
                changed = True
            if title is not _UNSET and title != entry.title:
                entry.title = title
                changed = True
            if version is not None and version != entry.version:
                entry.version = version
                changed = True
            if changed:
                self.entry_updates += 1
            return changed

        async def async_forward_entry_setups(self, entry: ConfigEntry, platforms) -> None:
            self._entries.setdefault(entry.entry_id, entry)
            self.forwarded_platforms = list(platforms)

        async def async_unload_platforms(self, entry: ConfigEntry, platforms) -> bool:
            await entry.async_run_unloads()
            return True

    class HomeAssistant:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {}
            self.services = ServiceRegistry()
            self.config_entries = ConfigEntriesManager()

        async def async_add_executor_job(self, func, *args):
            return func(*args)

    def callback(func):
        return func

    class _ManagedClientSessionStub:
        """Simulates HA's managed ClientSession where manual close() triggers frame warning."""

        def __init__(self, cookie_jar=None) -> None:
            self.cookie_jar = cookie_jar
            self.closed = False

        async def close(self) -> None:
            raise AssertionError(
                "Integration must not manually close a Home Assistant managed ClientSession"
            )

    def async_create_clientsession(
        hass, verify_ssl: bool = True, auto_cleanup: bool = True, *, cookie_jar=None, **kwargs
    ):
        if auto_cleanup:
            return _ManagedClientSessionStub(cookie_jar=cookie_jar)
        import aiohttp

        return aiohttp.ClientSession(cookie_jar=cookie_jar)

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

    @dataclass
    class DeviceEntry:
        id: str
        identifiers: set[tuple[str, str]] = field(default_factory=set)
        config_entries: set[str] = field(default_factory=set)
        name: str | None = None
        manufacturer: str | None = None
        model: str | None = None
        sw_version: str | None = None

    class DeviceRegistry:
        def __init__(self) -> None:
            self.devices: dict[str, DeviceEntry] = {}
            self._seq = 0

        def async_get_or_create(
            self,
            *,
            config_entry_id: str | None = None,
            identifiers: set[tuple[str, str]],
            name: str | None = None,
            manufacturer: str | None = None,
            model: str | None = None,
            sw_version: str | None = None,
            **kwargs,
        ) -> DeviceEntry:
            existing = self.async_get_device(identifiers=identifiers)
            if existing is not None:
                if config_entry_id is not None:
                    existing.config_entries.add(config_entry_id)
                return existing
            self._seq += 1
            entries = {config_entry_id} if config_entry_id is not None else set()
            dev = DeviceEntry(
                id=f"dev_{self._seq}",
                identifiers=set(identifiers),
                config_entries=entries,
                name=name,
                manufacturer=manufacturer,
                model=model,
                sw_version=sw_version,
            )
            self.devices[dev.id] = dev
            return dev

        def async_get_device(
            self, identifiers: set[tuple[str, str]] | None = None
        ) -> DeviceEntry | None:
            if not identifiers:
                return None
            for dev in self.devices.values():
                if dev.identifiers & identifiers:
                    return dev
            return None

        def async_update_device(
            self,
            device_id: str,
            *,
            remove_config_entry_id: str | None = None,
            **updates,
        ) -> DeviceEntry | None:
            dev = self.devices.get(device_id)
            if dev is None:
                return None
            if remove_config_entry_id is not None:
                dev.config_entries.discard(remove_config_entry_id)
                if not dev.config_entries:
                    self.devices.pop(device_id, None)
                    return None
            for key, value in updates.items():
                setattr(dev, key, value)
            return dev

        def async_remove_device(self, device_id: str) -> None:
            self.devices.pop(device_id, None)

    def async_get_device_registry(hass):
        if not hasattr(hass, "device_registry"):
            hass.device_registry = DeviceRegistry()
        return hass.device_registry

    class DeviceInfo(dict):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)

    # ------------------------------------------------------------------
    # Coordinator (mirrors real Home Assistant Core semantics)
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
            if config_entry is not None:
                hass.config_entries.async_add(config_entry)
            self.data = None
            self.last_update_success = True
            self.last_exception: Exception | None = None
            self._listeners = []

        def async_add_listener(self, update_callback):
            self._listeners.append(update_callback)

            def _remove():
                if update_callback in self._listeners:
                    self._listeners.remove(update_callback)

            return _remove

        def async_update_listeners(self) -> None:
            for listener in list(self._listeners):
                listener()

        async def async_config_entry_first_refresh(self):
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
                self.last_exception = None
            except ConfigEntryAuthFailed as exc:
                self.last_update_success = False
                self.last_exception = exc
                raise
            except UpdateFailed as exc:
                self.last_update_success = False
                self.last_exception = exc
                raise ConfigEntryNotReady(str(exc)) from exc
            self.async_update_listeners()

        async def async_refresh(self):
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
                self.last_exception = None
            except ConfigEntryAuthFailed as exc:
                self.last_update_success = False
                self.last_exception = exc
                if self.config_entry is not None:
                    self.config_entry.async_start_reauth(self.hass)
            except UpdateFailed as exc:
                self.last_update_success = False
                self.last_exception = exc
            self.async_update_listeners()

        async def async_request_refresh(self):
            await self.async_refresh()

        async def async_shutdown(self):
            self._listeners.clear()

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
        _attr_native_temperature_unit = None

        @property
        def native_current_temperature(self):
            return self._attr_native_current_temperature

        @property
        def native_target_temperature(self):
            return self._attr_native_target_temperature

        @property
        def native_temperature_unit(self):
            return self._attr_native_temperature_unit

        @property
        def current_temperature(self):
            return self._attr_native_current_temperature

        @property
        def target_temperature(self):
            return self._attr_native_target_temperature

        @property
        def temperature_unit(self):
            return self._attr_native_temperature_unit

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
    ha_aiohttp.async_create_clientsession = async_create_clientsession
    ha_cv.config_entry_only_config_schema = lambda domain: (lambda cfg: cfg)
    ha_typing.ConfigType = dict
    ha_dev_reg.DeviceInfo = DeviceInfo
    ha_dev_reg.DeviceRegistry = DeviceRegistry
    ha_dev_reg.async_get = async_get_device_registry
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
    ha_flow.AbortFlow = AbortFlow

    ha_helpers.aiohttp_client = ha_aiohttp
    ha_helpers.config_validation = ha_cv
    ha_helpers.typing = ha_typing
    ha_helpers.device_registry = ha_dev_reg
    ha_helpers.entity_registry = ha_ent_reg
    ha_util.percentage = ha_percentage

    for name, mod in {
        "homeassistant": ha,
        "homeassistant.const": ha_const,
        "homeassistant.config_entries": ha_config_entries,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exceptions,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.aiohttp_client": ha_aiohttp,
        "homeassistant.helpers.config_validation": ha_cv,
        "homeassistant.helpers.typing": ha_typing,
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
        vol.Schema = lambda schema, *args, **kwargs: (lambda value: value)
        vol.Required = lambda key, *args, **kwargs: key
        vol.Optional = lambda key, *args, **kwargs: key
        sys.modules["voluptuous"] = vol


install_ha_stubs()
