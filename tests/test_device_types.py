"""Entities follow a device's proven type on every platform, across restarts."""
from __future__ import annotations

import unittest

from tests.fake_cloud import FakeCloud, async_setup_coordinator, async_setup_platform

from custom_components.aigostar.const import (  # noqa: E402
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_KETTLE,
    DEVICE_TYPE_LIGHT,
    DOMAIN,
)
from custom_components.aigostar.fan import async_setup_entry as setup_fans  # noqa: E402
from custom_components.aigostar.light import async_setup_entry as setup_lights  # noqa: E402
from custom_components.aigostar.number import async_setup_entry as setup_numbers  # noqa: E402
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
    ("switch", setup_switches),
    ("water_heater", setup_water_heaters),
)
WHITE_PROPS = {"LightSwitch": 1, "Brightness": 100, "ColorTemperature": 50, "LightMode": 0}
FAN_PROPS = {"powerstate": 0, "windspeed": 1, "mode": 0, "appointmentClosingTime": 0, "buzzerSwitch": 1}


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

    async def test_proven_light_keeps_everything(self) -> None:
        cloud = FakeCloud([{"iotId": "bulb", "status": 1}], {"bulb": dict(WHITE_PROPS)})
        with cloud:
            hass, coord, platforms = await _setup_all()
            await coord.async_refresh()
            self.assertEqual(_registered(hass), {"light.bulb"})
            self.assertIsNotNone(er.async_get(hass).async_get_entity_id("light", DOMAIN, "bulb"))


if __name__ == "__main__":
    unittest.main()
