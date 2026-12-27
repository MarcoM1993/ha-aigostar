"""Tests for Aigostar smart kettles (water_heater + keep-warm switch)."""
from __future__ import annotations

import unittest

from tests.fake_cloud import FakeCloud, async_setup_coordinator, async_setup_platform

from custom_components.aigostar.alibaba_api import AlibabaIoTError  # noqa: E402
from homeassistant.exceptions import ServiceValidationError  # noqa: E402
from custom_components.aigostar.light import async_setup_entry as setup_lights  # noqa: E402
from custom_components.aigostar.switch import async_setup_entry as setup_switches  # noqa: E402
from custom_components.aigostar.water_heater import (  # noqa: E402
    async_setup_entry as setup_water_heaters,
)

KETTLE_PROPS = {
    "HeatingSwitch": 0,
    "temperature": 21,
    "Target_temperature": 80,
    "heatpreservation": 1,
}


def _kettle_cloud(status: int = 1) -> FakeCloud:
    return FakeCloud(
        [
            {
                "iotId": "kettle",
                "nickName": "Kettle ",
                "productName": "Bouilloire Électrique",
                "status": status,
            },
            {"iotId": "bulb", "status": 1},
        ],
        {
            "kettle": dict(KETTLE_PROPS),
            "bulb": {"LightSwitch": 1, "Brightness": 100, "ColorTemperature": 0},
        },
    )


class TestKettle(unittest.IsolatedAsyncioTestCase):
    async def test_state_from_properties(self) -> None:
        with _kettle_cloud():
            hass, entry, coord = await async_setup_coordinator()
            heaters = await async_setup_platform(hass, entry, coord, setup_water_heaters)
            switches = await async_setup_platform(hass, entry, coord, setup_switches)
            lights = await async_setup_platform(hass, entry, coord, setup_lights)

            self.assertEqual(set(heaters), {"kettle"})
            self.assertEqual(set(switches), {"kettle_keepwarm_switch"})
            self.assertEqual(set(lights), {"bulb"})

            kettle = heaters["kettle"]
            self.assertTrue(kettle.available)
            self.assertEqual(kettle.current_operation, "off")
            self.assertEqual(kettle._attr_native_current_temperature, 21)
            self.assertEqual(kettle._attr_native_target_temperature, 80)
            self.assertEqual(kettle._attr_native_temperature_unit, "°C")
            self.assertEqual(kettle._attr_device_info["name"], "Kettle")
            self.assertTrue(switches["kettle_keepwarm_switch"].is_on)

    async def test_commands(self) -> None:
        cloud = _kettle_cloud()
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            kettle = (await async_setup_platform(hass, entry, coord, setup_water_heaters))["kettle"]
            keep_warm = (await async_setup_platform(hass, entry, coord, setup_switches))[
                "kettle_keepwarm_switch"
            ]

            await kettle.async_turn_on()
            self.assertEqual(cloud.set_calls[-1], ("kettle", {"HeatingSwitch": 1}))
            self.assertEqual(kettle.current_operation, "electric")

            await kettle.async_set_operation_mode("off")
            self.assertEqual(cloud.set_calls[-1], ("kettle", {"HeatingSwitch": 0}))
            self.assertEqual(kettle.current_operation, "off")

            await kettle.async_set_temperature(temperature=72.6)
            self.assertEqual(cloud.set_calls[-1], ("kettle", {"Target_temperature": 73}))
            self.assertEqual(kettle._attr_native_target_temperature, 73)

            await kettle.async_set_temperature(temperature=120, operation_mode="electric")
            self.assertEqual(
                cloud.set_calls[-1],
                ("kettle", {"Target_temperature": 100, "HeatingSwitch": 1}),
            )
            await kettle.async_set_temperature(temperature=10)
            self.assertEqual(cloud.set_calls[-1], ("kettle", {"Target_temperature": 40}))

            calls = len(cloud.set_calls)
            with self.assertRaises(ServiceValidationError):
                await kettle.async_set_operation_mode("on")
            with self.assertRaises(ServiceValidationError):
                await kettle.async_set_temperature(temperature=90, operation_mode="boil")
            self.assertEqual(len(cloud.set_calls), calls)

            await keep_warm.async_turn_off()
            self.assertEqual(cloud.set_calls[-1], ("kettle", {"heatpreservation": 0}))
            self.assertFalse(keep_warm.is_on)

            # The stale shadow right after a command must not undo it
            await coord.async_refresh()
            self.assertFalse(keep_warm.is_on)
            self.assertEqual(kettle._attr_native_target_temperature, 40)

    async def test_offline_kettle_is_unavailable_not_a_light(self) -> None:
        cloud = _kettle_cloud(status=3)
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            heaters = await async_setup_platform(hass, entry, coord, setup_water_heaters)
            lights = await async_setup_platform(hass, entry, coord, setup_lights)

            # Recognized from its (French) product name before it ever reported
            self.assertFalse(heaters["kettle"].available)
            self.assertNotIn("kettle", lights)

            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            self.assertTrue(heaters["kettle"].available)
            self.assertEqual(heaters["kettle"]._attr_native_current_temperature, 21)

    async def test_failed_command_marks_unavailable(self) -> None:
        cloud = _kettle_cloud()
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            kettle = (await async_setup_platform(hass, entry, coord, setup_water_heaters))["kettle"]
            keep_warm = (await async_setup_platform(hass, entry, coord, setup_switches))[
                "kettle_keepwarm_switch"
            ]
            cloud.set_errors["kettle"] = AlibabaIoTError(9201, {"code": 9201})
            await kettle.async_turn_on()
            self.assertFalse(kettle.available)
            self.assertFalse(keep_warm.available)
            self.assertEqual(kettle.current_operation, "off")

    async def test_legacy_ha_2026_3_water_heater_attribute_names(self) -> None:
        import importlib
        from homeassistant.components import water_heater as ha_wh
        import custom_components.aigostar.water_heater as kettle_mod

        class LegacyWaterHeaterEntity:
            _attr_current_temperature = None
            _attr_target_temperature = None
            _attr_temperature_unit = None

        orig_cls = ha_wh.WaterHeaterEntity
        try:
            ha_wh.WaterHeaterEntity = LegacyWaterHeaterEntity
            importlib.reload(kettle_mod)
            self.assertEqual(kettle_mod._ATTR_CURRENT, "_attr_current_temperature")
            with _kettle_cloud():
                hass, entry, coord = await async_setup_coordinator()
                kettle = (
                    await async_setup_platform(hass, entry, coord, kettle_mod.async_setup_entry)
                )["kettle"]
                self.assertEqual(kettle._attr_current_temperature, 21)
                self.assertEqual(kettle._attr_target_temperature, 80)
                self.assertEqual(kettle._attr_temperature_unit, "°C")
        finally:
            ha_wh.WaterHeaterEntity = orig_cls
            importlib.reload(kettle_mod)


if __name__ == "__main__":
    unittest.main()
