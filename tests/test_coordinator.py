"""Unit tests for AigostarCoordinator, migration, unload, sibling sync, and platform commands."""
from __future__ import annotations

import asyncio
import time
import unittest
from unittest.mock import patch

from tests.fake_cloud import FakeCloud, async_setup_coordinator, async_setup_platform
from tests.ha_stubs import install_ha_stubs

install_ha_stubs()

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import (  # noqa: E402
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr  # noqa: E402

from custom_components.aigostar import (  # noqa: E402
    async_migrate_entry,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.aigostar.alibaba_api import (  # noqa: E402
    LEGACY_DEVICE_ID,
    AigostarCloud,
    AigostarConnectionError,
    AlibabaIoTError,
)
from custom_components.aigostar.const import (  # noqa: E402
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SESSION,
    DOMAIN,
    LEGACY_UNIQUE_ID,
)
from custom_components.aigostar.coordinator import (  # noqa: E402
    AigostarCoordinator,
    async_get_aigostar_clientsession,
)
from custom_components.aigostar.light import async_setup_entry as setup_lights  # noqa: E402
from custom_components.aigostar.sensor import async_setup_entry as setup_sensors  # noqa: E402
from custom_components.aigostar.switch import async_setup_entry as setup_switches  # noqa: E402


class TestAigostarIntegration(unittest.IsolatedAsyncioTestCase):
    """Test suite for online/offline tracking, shadow lag, sibling sync, migration, and unload."""

    async def test_online_offline_lifecycle_and_shadow_grace(self) -> None:
        cloud_devices = [
            {"iotId": "bulb_online", "nickName": "Kitchen 1", "status": 1},
            {"iotId": "bulb_unpowered", "nickName": "Bathroom", "status": 3},
        ]
        shadow_props = {
            "bulb_online": {"LightSwitch": 1, "Brightness": 100, "ColorTemperature": 50},
            "bulb_unpowered": {"LightSwitch": 1, "Brightness": 80, "ColorTemperature": 0},
        }
        cloud = FakeCloud(cloud_devices, shadow_props)
        get_calls: list[str] = []
        orig_get = cloud.get_properties

        async def tracked_get(iot_id, iot_token, *, base_url=None):
            get_calls.append(iot_id)
            return await orig_get(iot_id, iot_token, base_url=base_url)

        with cloud, patch.object(cloud, "get_properties", side_effect=tracked_get):
            hass, entry, coord = await async_setup_coordinator()

            # Only online bulb should query /thing/properties/get
            self.assertEqual(get_calls, ["bulb_online"])

            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            self.assertTrue(lights["bulb_online"].available)
            self.assertTrue(lights["bulb_online"].is_on)
            self.assertEqual(lights["bulb_online"].color_temp_kelvin, 4600)
            self.assertFalse(lights["bulb_unpowered"].available)

            # Command hits 9201 -> immediately unavailable without mutating cached attrs
            old_kelvin = lights["bulb_online"].color_temp_kelvin
            cloud.set_errors["bulb_online"] = AlibabaIoTError(
                9201, {"code": 9201, "message": "device offline"}
            )
            await lights["bulb_online"].async_turn_on(brightness=50, color_temp_kelvin=6500)
            self.assertFalse(lights["bulb_online"].available)
            self.assertEqual(lights["bulb_online"].color_temp_kelvin, old_kelvin)

            # Non-9201 error (e.g. 5092 property not found) raises HomeAssistantError
            # without falsely marking an online bulb offline
            cloud.set_errors.pop("bulb_online", None)
            await coord.async_refresh()
            self.assertTrue(lights["bulb_online"].available)
            cloud.set_errors["bulb_online"] = AlibabaIoTError(
                5092, {"code": 5092, "message": "property not found"}
            )
            with self.assertRaises(HomeAssistantError):
                await lights["bulb_online"].async_turn_on(brightness=100)
            self.assertTrue(lights["bulb_online"].available)
            cloud.set_errors.pop("bulb_online", None)

            # Mains power restored on bulb_unpowered (status 3 -> 1)
            cloud.devices[1]["status"] = 1
            await coord.async_refresh()
            self.assertTrue(lights["bulb_unpowered"].available)
            self.assertTrue(lights["bulb_unpowered"].is_on)
            self.assertEqual(lights["bulb_unpowered"].color_temp_kelvin, 2700)

            # Reactive 401 token refresh + dynamic new bulb discovery
            cloud.valid_tokens = {"refreshed-token-1"}
            cloud.devices.append({"iotId": "bulb_new", "nickName": "Studio", "status": 1})
            cloud.props["bulb_new"] = {
                "LightSwitch": 0,
                "Brightness": 50,
                "ColorTemperature": 100,
            }
            await coord.async_refresh()
            self.assertEqual(coord._iot_token, "refreshed-token-1")
            lights.refresh()
            self.assertIn("bulb_new", lights)
            self.assertTrue(lights["bulb_new"].available)
            self.assertFalse(lights["bulb_new"].is_on)

            # Post-command 4s shadow grace window protects freshly set values
            await lights["bulb_online"].async_turn_on(brightness=128, color_temp_kelvin=6000)
            self.assertEqual(lights["bulb_online"].brightness, 128)
            self.assertEqual(lights["bulb_online"].color_temp_kelvin, 6000)
            await coord.async_refresh()
            self.assertEqual(lights["bulb_online"].brightness, 128)
            self.assertEqual(lights["bulb_online"].color_temp_kelvin, 6000)

            # Device rename & unbind sync with HA Device Registry
            cloud.devices[0]["nickName"] = "Kitchen Main"
            await coord.async_refresh()
            dev_entry = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, "bulb_online")})
            self.assertIsNotNone(dev_entry)
            self.assertEqual(dev_entry.name, "Kitchen Main")

            cloud.devices.pop()  # unbind bulb_new
            await coord.async_refresh()
            self.assertFalse(lights["bulb_new"].available)

    async def test_sibling_entities_share_optimistic_state_and_offline_transitions(self) -> None:
        fryer_props = {"K": 0, "M": 3, "W": 180, "T": 15, "E": 0, "Z": 0, "G": 0}
        cloud = FakeCloud(
            [{"iotId": "fryer1", "nickName": "Fryer", "categoryKey": "Airfryer", "status": 1}],
            {"fryer1": fryer_props},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            switches = await async_setup_platform(hass, entry, coord, setup_switches)
            sensors = await async_setup_platform(hass, entry, coord, setup_sensors)

            cooking = switches["fryer1_cooking"]
            status = sensors["fryer1_status"]
            self.assertFalse(cooking.is_on)
            self.assertEqual(status.native_value, "standby")

            # Turning cooking on (K=2) immediately updates sibling status sensor to "running"
            await cooking.async_turn_on()
            self.assertTrue(cooking.is_on)
            self.assertEqual(status.native_value, "running")

            # A poll inside the 4s grace window while cloud shadow is still stale (K=0)
            # must keep BOTH cooking AND sibling status sensor at "running"!
            await coord.async_refresh()
            self.assertTrue(cooking.is_on)
            self.assertEqual(status.native_value, "running")

            # Once the 4s grace window expires, the stale cloud shadow (K=0) applies to both
            cooking._last_command_mono -= 5
            await coord.async_refresh()
            self.assertFalse(cooking.is_on)
            self.assertEqual(status.native_value, "standby")

            # And 9201 on cooking marks all sibling sensors unavailable immediately too
            cloud.set_errors["fryer1"] = AlibabaIoTError(9201, {"code": 9201})
            await cooking.async_turn_on()
            self.assertFalse(cooking.available)
            self.assertFalse(status.available)

    async def test_transient_refresh_network_outage_uses_cooldown_without_reauth(self) -> None:
        hass = HomeAssistant()
        entry = ConfigEntry(entry_id="entry_backoff")
        cloud = FakeCloud([], {})
        cloud.valid_tokens = set()
        cloud.refresh_error = AigostarConnectionError("WAN unreachable")
        cloud.set_errors["b1"] = AlibabaIoTError(401, {"code": 401})
        cloud.set_errors["b2"] = AlibabaIoTError(401, {"code": 401})

        coord = AigostarCoordinator(
            hass,
            entry,
            cloud=cloud,
            session={
                "iotToken": "expired_tok",
                "refreshToken": "r1",
                "identityId": "id1",
                "iotTokenExpire": 7200,
            },
        )
        coord._token_created -= 7000

        await coord.async_refresh()
        self.assertFalse(coord.last_update_success)
        # Transient network outage must NOT ask the user to re-enter credentials
        self.assertEqual(entry.reauth_started, 0)
        self.assertEqual(len(cloud.refresh_calls), 1)

        # Subsequent polls and concurrent commands during cooldown skip refresh calls
        await coord.async_refresh()
        results = await asyncio.gather(
            coord.async_set_device_properties("b1", {"LightSwitch": 1}),
            coord.async_set_device_properties("b2", {"LightSwitch": 1}),
        )
        self.assertEqual(results, [False, False])
        self.assertEqual(len(cloud.refresh_calls), 1)
        self.assertEqual(entry.reauth_started, 0)

    async def test_null_data_in_alibaba_responses(self) -> None:
        cloud = AigostarCloud(None)  # type: ignore[arg-type]
        with patch.object(cloud, "_call", return_value={"code": 200, "data": None}):
            self.assertEqual(await cloud.list_devices("tok"), [])
            self.assertEqual(await cloud.get_properties("id1", "tok"), {})

    async def test_migration_v5_to_v6_scrubs_password_and_migrates_unique_id(self) -> None:
        hass = HomeAssistant()
        legacy_entry = ConfigEntry(
            entry_id="legacy1",
            version=5,
            unique_id=LEGACY_UNIQUE_ID,
            data={
                CONF_EMAIL: "  User@Example.com ",
                CONF_PASSWORD: "plaintext_password",
                CONF_SESSION: {
                    "iotToken": "tok",
                    "refreshToken": "ref",
                    "identityId": "cloud-ident-99",
                    "issuedAt": time.time(),
                },
            },
        )
        hass.config_entries.async_add(legacy_entry)

        self.assertTrue(await async_migrate_entry(hass, legacy_entry))
        self.assertEqual(legacy_entry.version, 6)
        self.assertEqual(legacy_entry.unique_id, "cloud-ident-99")
        self.assertNotIn(CONF_PASSWORD, legacy_entry.data)
        self.assertEqual(legacy_entry.data[CONF_EMAIL], "User@Example.com")
        self.assertEqual(legacy_entry.data[CONF_DEVICE_ID], LEGACY_DEVICE_ID)

    async def test_multi_entry_setup_sync_service_and_unload(self) -> None:
        hass = HomeAssistant()
        now = time.time()

        missing_session_entry = ConfigEntry(entry_id="no_sess", data={CONF_EMAIL: "a@b.com"})
        with self.assertRaises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, missing_session_entry)

        cloud1 = FakeCloud(
            [{"iotId": "b1", "status": 1}, {"iotId": "shared_bulb", "status": 1}],
            {"b1": {"LightSwitch": 1}, "shared_bulb": {"LightSwitch": 1}},
        )
        cloud2 = FakeCloud(
            [{"iotId": "b2", "status": 1}, {"iotId": "shared_bulb", "status": 1}],
            {"b2": {"LightSwitch": 0}, "shared_bulb": {"LightSwitch": 1}},
        )

        e1 = ConfigEntry(
            entry_id="entry_one",
            data={
                CONF_EMAIL: "one@example.com",
                CONF_SESSION: {
                    "iotToken": "t1",
                    "refreshToken": "r1",
                    "identityId": "id1",
                    "issuedAt": now,
                },
            },
        )
        e2 = ConfigEntry(
            entry_id="entry_two",
            data={
                CONF_EMAIL: "two@example.com",
                CONF_SESSION: {
                    "iotToken": "t2",
                    "refreshToken": "r2",
                    "identityId": "id2",
                    "issuedAt": now,
                },
            },
        )

        with cloud1:
            cloud1.refresh_error = AigostarConnectionError("offline at boot")
            cloud1.valid_tokens = set()
            with self.assertRaises(ConfigEntryNotReady):
                await async_setup_entry(hass, e1)
            self.assertFalse(cloud1.closed)

            cloud1.refresh_error = None
            cloud1.valid_tokens = None
            self.assertTrue(await async_setup_entry(hass, e1))

        with cloud2:
            self.assertTrue(await async_setup_entry(hass, e2))

        # Shared cookie-less HA-managed ClientSession is reused and never manually closed
        shared_s1 = async_get_aigostar_clientsession(hass)
        shared_s2 = async_get_aigostar_clientsession(hass)
        self.assertIs(shared_s1, shared_s2)
        self.assertFalse(shared_s1.closed)

        self.assertIsNotNone(e1.runtime_data)
        self.assertIsNotNone(e2.runtime_data)

        # Register shared_bulb in DeviceRegistry under BOTH config entries
        dev_reg = dr.async_get(hass)
        dev_reg.async_get_or_create(
            config_entry_id="entry_one", identifiers={(DOMAIN, "shared_bulb")}, name="Shared"
        )
        dev_reg.async_get_or_create(
            config_entry_id="entry_two", identifiers={(DOMAIN, "shared_bulb")}, name="Shared"
        )
        # Unsharing shared_bulb from Account 1 preserves the DeviceEntry for Account 2
        cloud1.devices = [{"iotId": "b1", "status": 1}]
        await e1.runtime_data.async_refresh()
        shared_dev = dev_reg.async_get_device(identifiers={(DOMAIN, "shared_bulb")})
        self.assertIsNotNone(shared_dev)
        self.assertEqual(shared_dev.config_entries, {"entry_two"})

        # Unbinding shared_bulb from Account 2 as well removes the DeviceEntry completely
        cloud2.devices = [{"iotId": "b2", "status": 1}]
        await e2.runtime_data.async_refresh()
        self.assertIsNone(dev_reg.async_get_device(identifiers={(DOMAIN, "shared_bulb")}))

        # sync_devices can target a single account or all loaded accounts
        before1 = len(cloud1.base_urls)
        before2 = len(cloud2.base_urls)
        await hass.services.async_call(DOMAIN, "sync_devices", {"config_entry_id": "entry_one"})
        self.assertGreater(len(cloud1.base_urls), before1)
        self.assertEqual(len(cloud2.base_urls), before2)

        await hass.services.async_call(DOMAIN, "sync_devices")
        self.assertGreater(len(cloud2.base_urls), before2)

        # Unload entry_one cleanly while entry_two stays active (never closes HA session)
        self.assertTrue(await async_unload_entry(hass, e1))
        self.assertIsNone(e1.runtime_data)
        self.assertFalse(cloud1.closed)
        self.assertIn("entry_two", hass.data[DOMAIN])

        self.assertTrue(await async_unload_entry(hass, e2))
        self.assertFalse(cloud2.closed)
        self.assertEqual(hass.data[DOMAIN], {})
        self.assertFalse(shared_s1.closed)


if __name__ == "__main__":
    unittest.main()
