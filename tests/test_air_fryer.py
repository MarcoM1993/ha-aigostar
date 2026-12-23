"""Tests for Aigostar air fryers (cooking switch, program, settings, sensors)."""
from __future__ import annotations

import unittest

from tests.fake_cloud import FakeCloud, async_setup_coordinator, async_setup_platform

from custom_components.aigostar.alibaba_api import AlibabaIoTError  # noqa: E402
from custom_components.aigostar.const import (  # noqa: E402
    DEVICE_TYPE_AIR_FRYER,
    DEVICE_TYPE_LIGHT,
)
from custom_components.aigostar.devices import (  # noqa: E402
    device_type_from_metadata,
    device_type_from_properties,
    resolve_device_type,
)
from custom_components.aigostar.light import async_setup_entry as setup_lights  # noqa: E402
from custom_components.aigostar.number import async_setup_entry as setup_numbers  # noqa: E402
from custom_components.aigostar.select import async_setup_entry as setup_selects  # noqa: E402
from custom_components.aigostar.sensor import async_setup_entry as setup_sensors  # noqa: E402
from custom_components.aigostar.switch import async_setup_entry as setup_switches  # noqa: E402
from homeassistant.exceptions import ServiceValidationError  # noqa: E402

# Properties as listed in issue #25 for productKey a1MqVKrp9JA
FRYER_PROPS = {
    "K": 0,
    "M": 3,
    "W": 180,
    "T": 15,
    "F": 5,
    "Y": 0,
    "E": 0,
    "Z": 0,
    "G": 0,
    "LocalTimer": [],
}
FRYER_META = {
    "productKey": "a1MqVKrp9JA",
    "productName": "空气炸锅_7L_小匠_WB",
    "categoryKey": "Airfryer",
}
NUMBER_IDS = {"fryer_temperature", "fryer_cook_time", "fryer_flip_reminder", "fryer_delay_start"}
SENSOR_IDS = {"fryer_status", "fryer_error", "fryer_flip_food", "fryer_lid"}


def _fryer_cloud(status: int = 1) -> FakeCloud:
    return FakeCloud(
        [
            dict(FRYER_META, iotId="fryer", nickName="Air fryer", status=status),
            {"iotId": "bulb", "status": 1},
        ],
        {
            "fryer": dict(FRYER_PROPS),
            "bulb": {"LightSwitch": 1, "Brightness": 100, "ColorTemperature": 0},
        },
    )


async def _setup():
    hass, entry, coord = await async_setup_coordinator()
    platforms = {
        "switch": await async_setup_platform(hass, entry, coord, setup_switches),
        "select": await async_setup_platform(hass, entry, coord, setup_selects),
        "number": await async_setup_platform(hass, entry, coord, setup_numbers),
        "sensor": await async_setup_platform(hass, entry, coord, setup_sensors),
        "light": await async_setup_platform(hass, entry, coord, setup_lights),
    }
    return coord, platforms


class TestAirFryerDetection(unittest.TestCase):
    def test_properties_prove_an_air_fryer(self) -> None:
        self.assertEqual(device_type_from_properties(FRYER_PROPS), DEVICE_TYPE_AIR_FRYER)
        self.assertEqual(
            device_type_from_properties({"K": 0, "M": 1, "W": 80, "T": 1}),
            DEVICE_TYPE_AIR_FRYER,
        )
        # LightSwitch still wins
        self.assertEqual(
            device_type_from_properties(dict(FRYER_PROPS, LightSwitch=1)), DEVICE_TYPE_LIGHT
        )
        # Single letters prove nothing on their own: all four are needed
        for missing in ("K", "M", "W", "T"):
            props = {k: v for k, v in FRYER_PROPS.items() if k != missing}
            self.assertIsNone(device_type_from_properties(props), missing)

    def test_category_is_only_a_hint(self) -> None:
        self.assertEqual(device_type_from_metadata(FRYER_META), DEVICE_TYPE_AIR_FRYER)
        self.assertEqual(
            device_type_from_metadata({"categoryKey": " airfryer "}), DEVICE_TYPE_AIR_FRYER
        )
        # The localized product name is no hint
        self.assertEqual(
            device_type_from_metadata({"productName": FRYER_META["productName"]}),
            DEVICE_TYPE_LIGHT,
        )
        self.assertEqual(
            resolve_device_type(None, None, FRYER_META, {}), (DEVICE_TYPE_AIR_FRYER, False)
        )
        self.assertEqual(
            resolve_device_type(None, None, {}, FRYER_PROPS), (DEVICE_TYPE_AIR_FRYER, True)
        )


class TestAirFryer(unittest.IsolatedAsyncioTestCase):
    async def test_entities_and_state(self) -> None:
        with _fryer_cloud():
            coord, platforms = await _setup()
            self.assertEqual(coord.data["fryer"].device_type, DEVICE_TYPE_AIR_FRYER)
            self.assertTrue(coord.data["fryer"].type_confirmed)

            self.assertEqual(set(platforms["switch"]), {"fryer_cooking"})
            self.assertEqual(set(platforms["select"]), {"fryer_program"})
            self.assertEqual(set(platforms["number"]), NUMBER_IDS)
            self.assertEqual(set(platforms["sensor"]), SENSOR_IDS)
            self.assertEqual(set(platforms["light"]), {"bulb"})

            cooking = platforms["switch"]["fryer_cooking"]
            self.assertTrue(cooking.available)
            self.assertFalse(cooking.is_on)
            self.assertEqual(cooking._attr_translation_key, "cooking")
            self.assertEqual(cooking._attr_device_info["name"], "Air fryer")
            self.assertEqual(cooking._attr_device_info["model"], FRYER_META["productName"])

            program = platforms["select"]["fryer_program"]
            self.assertEqual(program.current_option, "fries")
            self.assertEqual(len(program._attr_options), 11)

            numbers = platforms["number"]
            self.assertEqual(numbers["fryer_temperature"].native_value, 180)
            self.assertEqual(numbers["fryer_temperature"]._attr_native_step, 10)
            self.assertEqual(numbers["fryer_temperature"]._attr_native_unit_of_measurement, "°C")
            self.assertEqual(numbers["fryer_cook_time"].native_value, 15)
            self.assertEqual(numbers["fryer_cook_time"]._attr_native_unit_of_measurement, "min")
            self.assertEqual(numbers["fryer_flip_reminder"].native_value, 5)
            self.assertEqual(numbers["fryer_delay_start"].native_value, 0)
            self.assertEqual(numbers["fryer_delay_start"]._attr_native_max_value, 960)

            sensors = platforms["sensor"]
            self.assertEqual(sensors["fryer_status"].native_value, "standby")
            self.assertEqual(sensors["fryer_status"].extra_state_attributes, {"code": 0})
            self.assertEqual(
                sensors["fryer_status"]._attr_options, ["standby", "setting", "running", "other"]
            )
            self.assertEqual(sensors["fryer_error"].native_value, "ok")
            self.assertEqual(sensors["fryer_error"].extra_state_attributes, {"code": 0})
            self.assertEqual(sensors["fryer_error"]._attr_entity_category, "diagnostic")
            self.assertEqual(sensors["fryer_flip_food"].native_value, "idle")
            self.assertIsNone(sensors["fryer_flip_food"].extra_state_attributes)
            self.assertEqual(sensors["fryer_lid"].native_value, "closed")
            for sensor in sensors.values():
                self.assertEqual(sensor._attr_device_class, "enum")
                self.assertIn(sensor.native_value, sensor._attr_options)

    async def test_state_follows_the_fryer(self) -> None:
        cloud = _fryer_cloud()
        with cloud:
            coord, platforms = await _setup()
            cooking = platforms["switch"]["fryer_cooking"]
            sensors = platforms["sensor"]

            cloud.props["fryer"].update(K=2, M="5", W="200", Z=1, G=True, E=225)
            await coord.async_refresh()
            self.assertTrue(cooking.is_on)
            self.assertEqual(platforms["select"]["fryer_program"].current_option, "chicken_leg")
            self.assertEqual(platforms["number"]["fryer_temperature"].native_value, 200)
            self.assertEqual(sensors["fryer_status"].native_value, "running")
            self.assertEqual(sensors["fryer_status"].extra_state_attributes, {"code": 2})
            self.assertEqual(sensors["fryer_flip_food"].native_value, "flip")
            self.assertEqual(sensors["fryer_lid"].native_value, "open")
            self.assertEqual(sensors["fryer_error"].native_value, "ntc_open")
            self.assertEqual(sensors["fryer_error"].extra_state_attributes, {"code": 225})

            # Setting is not cooking
            cloud.props["fryer"].update(K=1, E=226)
            await coord.async_refresh()
            self.assertFalse(cooking.is_on)
            self.assertEqual(sensors["fryer_status"].native_value, "setting")
            self.assertEqual(sensors["fryer_error"].native_value, "ntc_short")

            # An error code the TSL does not list is "other", with its code
            cloud.props["fryer"]["E"] = 99
            await coord.async_refresh()
            self.assertEqual(sensors["fryer_error"].native_value, "other")
            self.assertEqual(sensors["fryer_error"].extra_state_attributes, {"code": 99})

            # Garbage keeps the last good state
            cloud.props["fryer"].update(K="garbage", M="garbage", W=None, Z=None, G="maybe")
            await coord.async_refresh()
            self.assertFalse(cooking.is_on)
            self.assertEqual(sensors["fryer_status"].native_value, "setting")
            self.assertEqual(sensors["fryer_status"].extra_state_attributes, {"code": 1})
            self.assertEqual(platforms["select"]["fryer_program"].current_option, "chicken_leg")
            self.assertEqual(platforms["number"]["fryer_temperature"].native_value, 200)
            self.assertEqual(sensors["fryer_flip_food"].native_value, "flip")
            self.assertEqual(sensors["fryer_lid"].native_value, "open")

            # A running fryer moving to a power state the TSL does not list:
            # the switch reads off and the status no longer says running
            cloud.props["fryer"]["K"] = 2
            await coord.async_refresh()
            self.assertTrue(cooking.is_on)
            cloud.props["fryer"]["K"] = 3
            await coord.async_refresh()
            self.assertFalse(cooking.is_on)
            self.assertEqual(sensors["fryer_status"].native_value, "other")
            self.assertEqual(sensors["fryer_status"].extra_state_attributes, {"code": 3})
            self.assertIn(sensors["fryer_status"].native_value, sensors["fryer_status"]._attr_options)

            # A program code the TSL does not list is unknown, not the last program
            program = platforms["select"]["fryer_program"]
            cloud.props["fryer"]["M"] = 42
            await coord.async_refresh()
            self.assertIsNone(program.current_option)
            cloud.props["fryer"]["M"] = 3
            await coord.async_refresh()
            self.assertEqual(program.current_option, "fries")

    async def test_readings_are_shown_as_reported(self) -> None:
        cloud = _fryer_cloud()
        with cloud:
            coord, platforms = await _setup()
            numbers = platforms["number"]

            # Readings outside the TSL range are not clamped: a clamped reading
            # would show a setting the fryer does not have
            cloud.props["fryer"].update(W=0, T=0, F=45, Y=2000)
            await coord.async_refresh()
            self.assertEqual(numbers["fryer_temperature"].native_value, 0)
            self.assertEqual(numbers["fryer_cook_time"].native_value, 0)
            self.assertEqual(numbers["fryer_flip_reminder"].native_value, 45)
            self.assertEqual(numbers["fryer_delay_start"].native_value, 2000)

            # Nor snapped to the step, nor cut at the maximum (say, a keep-warm
            # program longer than the 60 min the TSL lists)
            cloud.props["fryer"].update(W=185, T=120)
            await coord.async_refresh()
            self.assertEqual(numbers["fryer_temperature"].native_value, 185)
            self.assertEqual(numbers["fryer_cook_time"].native_value, 120)

            # Commands are still rounded and clamped into the TSL range
            await numbers["fryer_cook_time"].async_set_native_value(120)
            self.assertEqual(cloud.set_calls[-1], ("fryer", {"T": 60}))
            self.assertEqual(numbers["fryer_cook_time"].native_value, 60)
            await numbers["fryer_temperature"].async_set_native_value(0)
            self.assertEqual(cloud.set_calls[-1], ("fryer", {"W": 80}))
            self.assertEqual(numbers["fryer_temperature"].native_value, 80)

    async def test_commands(self) -> None:
        cloud = _fryer_cloud()
        with cloud:
            coord, platforms = await _setup()
            cooking = platforms["switch"]["fryer_cooking"]
            program = platforms["select"]["fryer_program"]
            numbers = platforms["number"]

            await cooking.async_turn_on()
            self.assertEqual(cloud.set_calls[-1], ("fryer", {"K": 2}))
            self.assertTrue(cooking.is_on)

            # The stale shadow right after a command must not undo it
            await coord.async_refresh()
            self.assertTrue(cooking.is_on)

            await cooking.async_turn_off()
            self.assertEqual(cloud.set_calls[-1], ("fryer", {"K": 0}))
            self.assertFalse(cooking.is_on)

            await program.async_select_option("chicken_leg")
            self.assertEqual(cloud.set_calls[-1], ("fryer", {"M": 5}))
            self.assertEqual(program.current_option, "chicken_leg")
            await program.async_select_option("diy")
            self.assertEqual(cloud.set_calls[-1], ("fryer", {"M": 11}))

            calls = len(cloud.set_calls)
            with self.assertRaises(ServiceValidationError):
                await program.async_select_option("pizza")
            self.assertEqual(len(cloud.set_calls), calls)
            self.assertEqual(program.current_option, "diy")

            temperature = numbers["fryer_temperature"]
            for value, sent in ((187, 190), (250, 200), (30, 80), (84.9, 80), (160, 160)):
                await temperature.async_set_native_value(value)
                self.assertEqual(cloud.set_calls[-1], ("fryer", {"W": sent}), value)
                self.assertEqual(temperature.native_value, sent)

            for key, prop, value, sent in (
                ("fryer_cook_time", "T", 0, 1),
                ("fryer_cook_time", "T", 75, 60),
                ("fryer_cook_time", "T", 12.6, 13),
                ("fryer_flip_reminder", "F", 31, 30),
                ("fryer_flip_reminder", "F", 0, 0),
                ("fryer_delay_start", "Y", 1000, 960),
                ("fryer_delay_start", "Y", 90, 90),
            ):
                await numbers[key].async_set_native_value(value)
                self.assertEqual(cloud.set_calls[-1], ("fryer", {prop: sent}), (key, value))
                self.assertEqual(numbers[key].native_value, sent)

    async def test_offline_fryer_is_unavailable_not_a_light(self) -> None:
        cloud = _fryer_cloud(status=3)
        with cloud:
            coord, platforms = await _setup()
            # Recognized from its categoryKey before it ever reported
            self.assertEqual(coord.data["fryer"].device_type, DEVICE_TYPE_AIR_FRYER)
            self.assertFalse(coord.data["fryer"].type_confirmed)
            self.assertNotIn("fryer", platforms["light"])
            cooking = platforms["switch"]["fryer_cooking"]
            self.assertFalse(cooking.available)
            self.assertIsNone(cooking.is_on)
            self.assertIsNone(platforms["sensor"]["fryer_status"].native_value)

            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            self.assertTrue(coord.data["fryer"].type_confirmed)
            self.assertTrue(cooking.available)
            self.assertFalse(cooking.is_on)
            self.assertEqual(platforms["select"]["fryer_program"].current_option, "fries")

    async def test_failed_command_marks_unavailable(self) -> None:
        cloud = _fryer_cloud()
        with cloud:
            coord, platforms = await _setup()
            cooking = platforms["switch"]["fryer_cooking"]
            cloud.set_errors["fryer"] = AlibabaIoTError(9201, {"code": 9201})
            await cooking.async_turn_on()
            self.assertFalse(cooking.available)
            self.assertFalse(cooking.is_on)


if __name__ == "__main__":
    unittest.main()
