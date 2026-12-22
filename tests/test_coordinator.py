"""Unit tests for AigostarCoordinator, AigostarLight, and Alibaba IoT API helpers."""
from __future__ import annotations

import asyncio
import sys
import types
import unittest
from unittest.mock import patch


def _install_ha_stubs() -> None:
    """Install minimal Home Assistant module stubs so tests run without full HA installed."""
    if "homeassistant" in sys.modules:
        return

    ha = types.ModuleType("homeassistant")
    ha_config_entries = types.ModuleType("homeassistant.config_entries")
    ha_core = types.ModuleType("homeassistant.core")
    ha_exceptions = types.ModuleType("homeassistant.exceptions")
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_dev_reg = types.ModuleType("homeassistant.helpers.device_registry")
    ha_ent_plat = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_coord = types.ModuleType("homeassistant.helpers.update_coordinator")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_light = types.ModuleType("homeassistant.components.light")
    ha_flow = types.ModuleType("homeassistant.data_entry_flow")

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
        async def async_forward_entry_setups(self, entry, platforms) -> None:
            return None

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

    class DeviceInfo(dict):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)

    class ColorMode:
        COLOR_TEMP = "color_temp"

    class LightEntity:
        pass

    ha_config_entries.ConfigEntry = ConfigEntry
    ha_core.HomeAssistant = HomeAssistant
    ha_core.ServiceCall = ServiceCall
    ha_core.callback = callback
    ha_exceptions.ConfigEntryNotReady = ConfigEntryNotReady
    ha_exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    ha_dev_reg.DeviceInfo = DeviceInfo
    ha_ent_plat.AddEntitiesCallback = object
    ha_coord.DataUpdateCoordinator = DataUpdateCoordinator
    ha_coord.CoordinatorEntity = CoordinatorEntity
    ha_coord.UpdateFailed = UpdateFailed
    ha_light.ATTR_BRIGHTNESS = "brightness"
    ha_light.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"
    ha_light.ColorMode = ColorMode
    ha_light.LightEntity = LightEntity
    ha_flow.FlowResult = dict

    for name, mod in {
        "homeassistant": ha,
        "homeassistant.config_entries": ha_config_entries,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exceptions,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.device_registry": ha_dev_reg,
        "homeassistant.helpers.entity_platform": ha_ent_plat,
        "homeassistant.helpers.update_coordinator": ha_coord,
        "homeassistant.components": ha_comp,
        "homeassistant.components.light": ha_light,
        "homeassistant.data_entry_flow": ha_flow,
    }.items():
        sys.modules[name] = mod


_install_ha_stubs()

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady  # noqa: E402
from homeassistant.helpers.update_coordinator import UpdateFailed  # noqa: E402

from custom_components.aigostar import async_setup_entry  # noqa: E402
from custom_components.aigostar.alibaba_api import (  # noqa: E402
    AigostarAuthError,
    AlibabaIoTError,
    NeedSecurityCodeError,
    get_device_properties_sync,
    list_devices_sync,
)
from custom_components.aigostar.const import CONF_EMAIL, CONF_PASSWORD, DOMAIN  # noqa: E402
from custom_components.aigostar.coordinator import AigostarCoordinator  # noqa: E402
from custom_components.aigostar.light import async_setup_entry as setup_lights  # noqa: E402


class TestAigostarIntegration(unittest.IsolatedAsyncioTestCase):
    """Test suite for online/offline tracking, shadow lag, and token renewal."""

    async def test_online_offline_lifecycle_and_shadow_grace(self) -> None:
        hass = HomeAssistant()
        entry = ConfigEntry(entry_id="test_entry")

        cloud_devices = [
            {"iotId": "bulb_online", "nickName": "Kitchen 1", "status": 1},
            {"iotId": "bulb_unpowered", "nickName": "Bathroom", "status": 3},
        ]
        shadow_props = {
            "bulb_online": {"LightSwitch": 1, "Brightness": 100, "ColorTemperature": 50},
            # Cached shadow stays LightSwitch=1 even when Sonoff cut mains power
            "bulb_unpowered": {"LightSwitch": 1, "Brightness": 80, "ColorTemperature": 0},
        }
        get_calls: list[str] = []
        set_behavior: dict[str, Exception | None] = {}

        def fake_list_devices(app_key, app_secret, iot_token):
            if iot_token == "expired_token":
                raise AlibabaIoTError(401, {"code": 401, "message": "request auth error."})
            return list(cloud_devices)

        def fake_get_props(iot_id, app_key, app_secret, iot_token):
            get_calls.append(iot_id)
            return dict(shadow_props[iot_id])

        def fake_set_props(iot_id, items, app_key, app_secret, iot_token):
            err = set_behavior.get(iot_id)
            if err:
                raise err
            shadow_props[iot_id].update(items)

        def fake_refresh(refresh_token, identity_id, app_key, app_secret):
            return {
                "iotToken": "fresh_token",
                "refreshToken": "r2",
                "identityId": "id1",
                "iotTokenExpire": 7200,
            }

        with (
            patch(
                "custom_components.aigostar.coordinator.list_devices_sync",
                side_effect=fake_list_devices,
            ),
            patch(
                "custom_components.aigostar.coordinator.get_device_properties_sync",
                side_effect=fake_get_props,
            ),
            patch(
                "custom_components.aigostar.coordinator.set_device_properties_sync",
                side_effect=fake_set_props,
            ),
            patch(
                "custom_components.aigostar.coordinator.refresh_iot_token_sync",
                side_effect=fake_refresh,
            ),
        ):
            coord = AigostarCoordinator(
                hass,
                entry,
                email="u@example.com",
                password="pw",
                app_key="k",
                app_secret="s",
                session={
                    "iotToken": "tok1",
                    "refreshToken": "r1",
                    "identityId": "id1",
                    "iotTokenExpire": 7200,
                },
            )
            await coord.async_config_entry_first_refresh()

            # Only online bulb should query /thing/properties/get
            self.assertEqual(get_calls, ["bulb_online"])

            hass.data[DOMAIN] = {entry.entry_id: coord}
            added_entities = []

            def add_entities(ents):
                for e in ents:
                    coord.async_add_listener(e._handle_coordinator_update)
                    added_entities.append(e)

            await setup_lights(hass, entry, add_entities)
            by_id = {e._attr_unique_id: e for e in added_entities}

            self.assertTrue(by_id["bulb_online"].available)
            self.assertTrue(by_id["bulb_online"].is_on)
            self.assertEqual(by_id["bulb_online"].color_temp_kelvin, 4600)
            self.assertFalse(by_id["bulb_unpowered"].available)

            # Command hits 9201 -> immediately unavailable without mutating cached attrs
            old_kelvin = by_id["bulb_online"].color_temp_kelvin
            set_behavior["bulb_online"] = AlibabaIoTError(
                9201, {"code": 9201, "message": "device offline"}
            )
            await by_id["bulb_online"].async_turn_on(brightness=50, color_temp_kelvin=6500)
            self.assertFalse(by_id["bulb_online"].available)
            self.assertEqual(by_id["bulb_online"].color_temp_kelvin, old_kelvin)

            # Mains power restored on bulb_unpowered (status 3 -> 1)
            cloud_devices[1]["status"] = 1
            set_behavior.pop("bulb_online", None)
            await coord.async_refresh()
            self.assertTrue(by_id["bulb_unpowered"].available)
            self.assertTrue(by_id["bulb_unpowered"].is_on)
            self.assertEqual(by_id["bulb_unpowered"].color_temp_kelvin, 2700)

            # Reactive 401 token refresh + dynamic new bulb discovery
            coord._iot_token = "expired_token"
            cloud_devices.append({"iotId": "bulb_new", "nickName": "Studio", "status": 1})
            shadow_props["bulb_new"] = {
                "LightSwitch": 0,
                "Brightness": 50,
                "ColorTemperature": 100,
            }
            await coord.async_refresh()
            self.assertEqual(coord._iot_token, "fresh_token")
            by_id = {e._attr_unique_id: e for e in added_entities}
            self.assertIn("bulb_new", by_id)
            self.assertTrue(by_id["bulb_new"].available)
            self.assertFalse(by_id["bulb_new"].is_on)

            # Post-command 4s shadow grace window protects freshly set values
            with patch(
                "custom_components.aigostar.coordinator.set_device_properties_sync",
                return_value=None,
            ):
                await by_id["bulb_online"].async_turn_on(
                    brightness=128, color_temp_kelvin=6000
                )
                self.assertEqual(by_id["bulb_online"].brightness, 128)
                self.assertEqual(by_id["bulb_online"].color_temp_kelvin, 6000)
                await coord.async_refresh()
                self.assertEqual(by_id["bulb_online"].color_temp_kelvin, 6000)

    async def test_token_refresh_failure_backoff_prevents_login_storm(self) -> None:
        hass = HomeAssistant()
        entry = ConfigEntry(entry_id="entry_backoff")

        refresh_calls = 0
        login_calls = 0

        def failing_refresh(refresh_token, identity_id, app_key, app_secret):
            nonlocal refresh_calls
            refresh_calls += 1
            raise AlibabaIoTError(20050, {"code": 20050, "message": "refresh invalid"})

        def failing_login(email, password, app_key, app_secret):
            nonlocal login_calls
            login_calls += 1
            raise RuntimeError("UC temporarily unavailable")

        def expired_list_devices(app_key, app_secret, iot_token):
            raise AlibabaIoTError(401, {"code": 401, "message": "unauthorized"})

        def expired_set_props(iot_id, items, app_key, app_secret, iot_token):
            raise AlibabaIoTError(401, {"code": 401, "message": "unauthorized"})

        with (
            patch(
                "custom_components.aigostar.coordinator.refresh_iot_token_sync",
                side_effect=failing_refresh,
            ),
            patch(
                "custom_components.aigostar.coordinator.full_login_sync",
                side_effect=failing_login,
            ),
            patch(
                "custom_components.aigostar.coordinator.list_devices_sync",
                side_effect=expired_list_devices,
            ),
            patch(
                "custom_components.aigostar.coordinator.set_device_properties_sync",
                side_effect=expired_set_props,
            ),
        ):
            coord = AigostarCoordinator(
                hass,
                entry,
                email="u@example.com",
                password="pw",
                app_key="k",
                app_secret="s",
                session={
                    "iotToken": "expired_tok",
                    "refreshToken": "r1",
                    "identityId": "id1",
                    "iotTokenExpire": 7200,
                },
            )
            # Simulate token already inside pre-expiry margin AND rejected with 401
            coord._token_created -= 7000

            with self.assertRaises(UpdateFailed):
                await coord.async_refresh()

            # Proactive check tried once; reactive 401 in the same cycle respected cooldown!
            self.assertEqual(refresh_calls, 1)
            self.assertEqual(login_calls, 1)

            # A second poll 30s later + concurrent 401 calls also respect cooldown
            with self.assertRaises(UpdateFailed):
                await coord.async_refresh()

            results = await asyncio.gather(
                coord.async_set_device_properties("b1", {"LightSwitch": 1}),
                coord.async_set_device_properties("b2", {"LightSwitch": 1}),
            )
            self.assertEqual(results, [False, False])
            self.assertEqual(refresh_calls, 1)
            self.assertEqual(login_calls, 1)

    def test_null_data_in_alibaba_responses(self) -> None:
        with patch(
            "custom_components.aigostar.alibaba_api._call_sync",
            return_value={"code": 200, "data": None},
        ):
            self.assertEqual(list_devices_sync("k", "s", "tok"), [])
            self.assertEqual(get_device_properties_sync("id1", "k", "s", "tok"), {})

    async def test_setup_entry_auth_failed_vs_not_ready_and_sync_service(self) -> None:
        hass = HomeAssistant()
        entry = ConfigEntry(
            entry_id="e1",
            data={CONF_EMAIL: "u@example.com", CONF_PASSWORD: "bad"},
        )

        with patch(
            "custom_components.aigostar.full_login_sync",
            side_effect=AigostarAuthError("wrong password"),
        ):
            with self.assertRaises(ConfigEntryAuthFailed):
                await async_setup_entry(hass, entry)

        with patch(
            "custom_components.aigostar.full_login_sync",
            side_effect=NeedSecurityCodeError("code needed"),
        ):
            with self.assertRaises(ConfigEntryAuthFailed):
                await async_setup_entry(hass, entry)

        with patch(
            "custom_components.aigostar.full_login_sync",
            side_effect=OSError("DNS failure"),
        ):
            with self.assertRaises(ConfigEntryNotReady):
                await async_setup_entry(hass, entry)

        refresh_count = 0

        def ok_list_devices(app_key, app_secret, iot_token):
            nonlocal refresh_count
            refresh_count += 1
            return []

        with (
            patch(
                "custom_components.aigostar.full_login_sync",
                return_value={"iotToken": "t1", "iotTokenExpire": 7200},
            ),
            patch(
                "custom_components.aigostar.coordinator.list_devices_sync",
                side_effect=ok_list_devices,
            ),
        ):
            ok = await async_setup_entry(hass, entry)
            self.assertTrue(ok)
            self.assertEqual(refresh_count, 1)

            await hass.services.async_call(DOMAIN, "sync_devices")
            self.assertEqual(refresh_count, 2)


if __name__ == "__main__":
    unittest.main()
