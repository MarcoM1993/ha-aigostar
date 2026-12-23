"""Entities follow a device's proven type on every platform, across restarts."""
from __future__ import annotations

import unittest

from tests.fake_cloud import FakeCloud, async_setup_coordinator, async_setup_platform

from custom_components.aigostar.const import (  # noqa: E402
    DEVICE_TYPE_AIR_FRYER,
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_GATEWAY,
    DEVICE_TYPE_KETTLE,
    DEVICE_TYPE_LIGHT,
    DOMAIN,
)
from custom_components.aigostar.devices import is_gateway, resolve_device_type  # noqa: E402
from custom_components.aigostar.fan import async_setup_entry as setup_fans  # noqa: E402
from custom_components.aigostar.light import async_setup_entry as setup_lights  # noqa: E402
from custom_components.aigostar.number import async_setup_entry as setup_numbers  # noqa: E402
from custom_components.aigostar.select import async_setup_entry as setup_selects  # noqa: E402
from custom_components.aigostar.sensor import async_setup_entry as setup_sensors  # noqa: E402
from custom_components.aigostar.switch import async_setup_entry as setup_switches  # noqa: E402
from custom_components.aigostar.water_heater import (  # noqa: E402
    async_setup_entry as setup_water_heaters,
)
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

PLATFORMS = (
    ("light", setup_lights),
    ("fan", setup_fans),
    ("number", setup_numbers),
    ("select", setup_selects),
    ("sensor", setup_sensors),
    ("switch", setup_switches),
    ("water_heater", setup_water_heaters),
)
WHITE_PROPS = {"LightSwitch": 1, "Brightness": 100, "ColorTemperature": 50, "LightMode": 0}
FAN_PROPS = {"powerstate": 0, "windspeed": 1, "mode": 0, "appointmentClosingTime": 0, "buzzerSwitch": 1}
FRYER_PROPS = {"K": 0, "M": 1, "W": 180, "T": 15, "F": 0, "Y": 0, "E": 0, "Z": 0, "G": 0}
FRYER_ENTITIES = {
    "switch.fryer_cooking",
    "select.fryer_program",
    "number.fryer_temperature",
    "number.fryer_cook_time",
    "number.fryer_flip_reminder",
    "number.fryer_delay_start",
    "sensor.fryer_status",
    "sensor.fryer_error",
    "sensor.fryer_flip_food",
    "sensor.fryer_lid",
}
# Metadata as /uc/listBindingByAccount sends it for the "Filament lamp" bulbs
BULB_META = {"nodeType": "DEVICE", "isEdgeGateway": False, "thingType": "DEVICE"}
# The gateway's real nodeType has not been seen yet: "GATEWAY" is assumed
GATEWAY_META = {"nodeType": "GATEWAY", "isEdgeGateway": False, "productName": "Smart Mesh Gw"}
# Made-up gateway properties: none of them proves a device type
GATEWAY_PROPS = {"MeshNetworkStatus": 1, "SubDeviceCount": 8}


async def _setup_all(hass: HomeAssistant | None = None):
    hass, entry, coord = await async_setup_coordinator(hass)
    platforms = {
        domain: await async_setup_platform(hass, entry, coord, setup, domain)
        for domain, setup in PLATFORMS
    }
    return hass, coord, platforms


def _registered(hass: HomeAssistant) -> set[str]:
    return set(er.async_get(hass).entities.values())


class TestDeviceTypeChanges(unittest.IsolatedAsyncioTestCase):
    async def test_guessed_fan_that_is_a_light(self) -> None:
        # Never seen before, offline, with a "fan" category but a bulb's shadow
        cloud = FakeCloud([{"iotId": "odd", "categoryKey": "fan", "status": 3}], {"odd": dict(WHITE_PROPS)})
        with cloud:
            hass, coord, platforms = await _setup_all()
            self.assertEqual(coord.data["odd"].device_type, DEVICE_TYPE_FAN)
            self.assertEqual(
                _registered(hass), {"fan.odd", "number.odd_timer", "switch.odd_buzzer"}
            )

            # Online, the properties prove a light: the fan entities go, the light comes
            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            for platform in platforms.values():
                platform.refresh()
            self.assertEqual(coord.data["odd"].device_type, DEVICE_TYPE_LIGHT)
            self.assertTrue(coord.data["odd"].type_confirmed)
            self.assertEqual(_registered(hass), {"light.odd"})
            self.assertIn("odd", platforms["light"])

            # Another refresh changes nothing and adds no duplicates
            await coord.async_refresh()
            self.assertEqual(_registered(hass), {"light.odd"})
            self.assertEqual(len(platforms["light"].refresh()), 1)

            # Restart with the bulb offline: the registered light wins over the category
            cloud.devices[0]["status"] = 3
            hass, coord, platforms = await _setup_all(hass)
            self.assertEqual(coord.data["odd"].device_type, DEVICE_TYPE_LIGHT)
            self.assertEqual(_registered(hass), {"light.odd"})
            self.assertEqual(platforms["fan"], {})

    async def test_guessed_kettle_that_is_a_fan(self) -> None:
        cloud = FakeCloud(
            [{"iotId": "dev", "productName": "Smart Kettle", "status": 3}],
            {"dev": dict(FAN_PROPS)},
        )
        with cloud:
            hass, coord, platforms = await _setup_all()
            self.assertEqual(coord.data["dev"].device_type, DEVICE_TYPE_KETTLE)
            self.assertEqual(_registered(hass), {"water_heater.dev", "switch.dev_keepwarm_switch"})

            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            for platform in platforms.values():
                platform.refresh()
            self.assertEqual(
                _registered(hass), {"fan.dev", "number.dev_timer", "switch.dev_buzzer"}
            )
            # The switch platform rebuilt the device's switches for its real type
            self.assertIn("dev_buzzer", platforms["switch"])

    async def test_light_of_an_air_fryer_is_replaced(self) -> None:
        cloud = FakeCloud(
            [{"iotId": "fryer", "categoryKey": "Airfryer", "status": 3}],
            {"fryer": dict(FRYER_PROPS)},
        )
        with cloud:
            hass = HomeAssistant()
            # Earlier versions created a light for every device
            er.async_get(hass).add("light", DOMAIN, "fryer")
            hass, coord, platforms = await _setup_all(hass)
            # Offline: the registered light wins over the category, nothing is deleted
            self.assertEqual(coord.data["fryer"].device_type, DEVICE_TYPE_LIGHT)
            self.assertEqual(_registered(hass), {"light.fryer"})

            # Online, the properties prove an air fryer: the light goes
            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            for platform in platforms.values():
                platform.refresh()
            self.assertEqual(coord.data["fryer"].device_type, DEVICE_TYPE_AIR_FRYER)
            self.assertTrue(coord.data["fryer"].type_confirmed)
            self.assertEqual(_registered(hass), FRYER_ENTITIES)
            self.assertIn("fryer_cooking", platforms["switch"])

            # Restart offline, without a category: the cooking switch in the
            # registry keeps it an air fryer
            del cloud.devices[0]["categoryKey"]
            cloud.devices[0]["status"] = 3
            hass, coord, platforms = await _setup_all(hass)
            self.assertEqual(coord.data["fryer"].device_type, DEVICE_TYPE_AIR_FRYER)
            self.assertFalse(coord.data["fryer"].type_confirmed)
            self.assertEqual(_registered(hass), FRYER_ENTITIES)
            self.assertEqual(platforms["light"], {})
            self.assertIn("fryer_cooking", platforms["switch"])

    async def test_proven_light_keeps_everything(self) -> None:
        cloud = FakeCloud([{"iotId": "bulb", "status": 1}], {"bulb": dict(WHITE_PROPS)})
        with cloud:
            hass, coord, platforms = await _setup_all()
            await coord.async_refresh()
            self.assertEqual(_registered(hass), {"light.bulb"})
            self.assertIsNotNone(er.async_get(hass).async_get_entity_id("light", DOMAIN, "bulb"))


class TestGatewayClassification(unittest.TestCase):
    def test_gateway_metadata(self) -> None:
        self.assertTrue(is_gateway({"nodeType": "GATEWAY"}))
        self.assertTrue(is_gateway({"nodeType": " gateway "}))
        self.assertTrue(is_gateway({"nodeType": "DEVICE", "isEdgeGateway": True}))
        self.assertTrue(is_gateway({"isEdgeGateway": "true"}))
        self.assertTrue(is_gateway({"isEdgeGateway": 1}))
        self.assertFalse(is_gateway(BULB_META))
        self.assertFalse(is_gateway({"nodeType": "DEVICE", "isEdgeGateway": "false"}))
        self.assertFalse(is_gateway({"nodeType": None, "isEdgeGateway": None}))
        self.assertFalse(is_gateway({"isEdgeGateway": "garbage"}))
        self.assertFalse(is_gateway({}))

    def test_resolution_order(self) -> None:
        # Gateway metadata wins over the registry (v2.x registered a light for
        # every device) and over the light fallback, unconfirmed
        self.assertEqual(
            resolve_device_type(None, DEVICE_TYPE_LIGHT, GATEWAY_META, {}),
            (DEVICE_TYPE_GATEWAY, False),
        )
        self.assertEqual(
            resolve_device_type(None, None, GATEWAY_META, GATEWAY_PROPS),
            (DEVICE_TYPE_GATEWAY, False),
        )
        self.assertEqual(
            resolve_device_type(None, None, {"isEdgeGateway": True}, {}),
            (DEVICE_TYPE_GATEWAY, False),
        )
        # Properties that prove a type win over the metadata
        self.assertEqual(
            resolve_device_type(None, None, GATEWAY_META, dict(GATEWAY_PROPS, LightSwitch=1)),
            (DEVICE_TYPE_LIGHT, True),
        )
        self.assertEqual(
            resolve_device_type(None, None, GATEWAY_META, FAN_PROPS),
            (DEVICE_TYPE_FAN, True),
        )
        # A poll without proof keeps what the device already was this session
        self.assertEqual(
            resolve_device_type((DEVICE_TYPE_LIGHT, True), None, GATEWAY_META, {}),
            (DEVICE_TYPE_LIGHT, True),
        )
        # The bulbs' own metadata changes nothing
        self.assertEqual(
            resolve_device_type(None, DEVICE_TYPE_LIGHT, BULB_META, {}),
            (DEVICE_TYPE_LIGHT, False),
        )
        self.assertEqual(resolve_device_type(None, None, BULB_META, {}), (DEVICE_TYPE_LIGHT, False))


class TestGateways(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_gets_no_entities(self) -> None:
        cloud = FakeCloud(
            [
                dict(BULB_META, iotId="bulb", status=1),
                dict(GATEWAY_META, iotId="gw", status=1),
                dict(GATEWAY_META, iotId="gw_off", status=3),
                {"iotId": "edge", "isEdgeGateway": True, "status": 1},
            ],
            {"bulb": dict(WHITE_PROPS), "gw": dict(GATEWAY_PROPS), "edge": {}},
        )
        with cloud:
            hass, coord, platforms = await _setup_all()
            for iot_id in ("gw", "gw_off", "edge"):
                self.assertEqual(coord.data[iot_id].device_type, DEVICE_TYPE_GATEWAY, iot_id)
                self.assertFalse(coord.data[iot_id].type_confirmed, iot_id)
            self.assertEqual(_registered(hass), {"light.bulb"})

            # Still nothing after more polls, with the offline gateway back online
            cloud.devices[2]["status"] = 1
            await coord.async_refresh()
            await coord.async_refresh()
            for platform in platforms.values():
                platform.refresh()
            self.assertEqual(_registered(hass), {"light.bulb"})
            self.assertEqual(set(platforms["light"]), {"bulb"})

    async def test_registered_light_of_a_gateway_is_kept_but_not_provided(self) -> None:
        cloud = FakeCloud(
            [dict(GATEWAY_META, iotId="gw", status=1)],
            {"gw": dict(GATEWAY_PROPS)},
        )
        with cloud:
            hass = HomeAssistant()
            # Earlier versions created a light for the gateway too
            er.async_get(hass).add("light", DOMAIN, "gw")
            hass, coord, platforms = await _setup_all(hass)
            self.assertEqual(coord.data["gw"].device_type, DEVICE_TYPE_GATEWAY)
            # Metadata proves nothing, so nothing is deleted: the registry entry
            # stays (Home Assistant shows it as no longer provided) and no light
            # entity is built for it
            await coord.async_refresh()
            for platform in platforms.values():
                platform.refresh()
            self.assertEqual(_registered(hass), {"light.gw"})
            self.assertEqual(platforms["light"], {})

    async def test_gateway_that_reports_light_switch_is_a_light(self) -> None:
        cloud = FakeCloud(
            [dict(GATEWAY_META, iotId="gw", status=3)],
            {"gw": dict(WHITE_PROPS)},
        )
        with cloud:
            hass = HomeAssistant()
            er.async_get(hass).add("light", DOMAIN, "gw")
            hass, coord, platforms = await _setup_all(hass)
            # Offline: the gateway metadata decides, the light is not provided
            self.assertEqual(coord.data["gw"].device_type, DEVICE_TYPE_GATEWAY)
            self.assertEqual(platforms["light"], {})

            # Online, LightSwitch proves a light: it gets its light entity back
            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            self.assertEqual(coord.data["gw"].device_type, DEVICE_TYPE_LIGHT)
            self.assertTrue(coord.data["gw"].type_confirmed)
            self.assertEqual(set(platforms["light"].refresh()), {"gw"})
            self.assertEqual(_registered(hass), {"light.gw"})


if __name__ == "__main__":
    unittest.main()
