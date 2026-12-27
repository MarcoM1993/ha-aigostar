"""Tests for device classification, value parsing and RGB/HS colour on lights."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from tests.fake_cloud import COORDINATOR, FakeCloud, async_setup_coordinator, async_setup_platform

from custom_components.aigostar.alibaba_api import AlibabaIoTError  # noqa: E402
from custom_components.aigostar.const import (  # noqa: E402
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_KETTLE,
    DEVICE_TYPE_LIGHT,
    DOMAIN,
)
from custom_components.aigostar.devices import (  # noqa: E402
    device_type_from_metadata,
    device_type_from_properties,
    resolve_device_type,
    to_bool,
    to_int,
    to_number,
    to_struct,
)
from custom_components.aigostar.light import (  # noqa: E402
    AigostarLight,
    async_setup_entry as setup_lights,
    detect_color_support,
    light_type_color_support,
)
from homeassistant.components.light import ColorMode  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

RGB_PROPS = {
    "LightSwitch": 1,
    "Brightness": 51,
    "ColorTemperature": 0,
    "LightMode": 1,
    "HSVColor": {"Hue": 120, "Saturation": 100, "Value": 51},
}
WHITE_PROPS = {"LightSwitch": 1, "Brightness": 100, "ColorTemperature": 50, "LightMode": 0}
# What the "Filament lamp" (a1gRg58FW1e) reports: its TSL has LightType but no HSVColor
FILAMENT_PROPS = {
    "LightType": 1,
    "LightSwitch": 1,
    "ColorTemperature": 0,
    "LightMode": 0,
    "Brightness": 90,
}
WHITE_AND_COLOR = {ColorMode.COLOR_TEMP, ColorMode.HS}
WHITE_ONLY = {ColorMode.COLOR_TEMP}


class TestClassification(unittest.TestCase):
    def test_properties_prove_the_type(self) -> None:
        self.assertEqual(
            device_type_from_properties({"powerstate": 1, "windspeed": 2}), DEVICE_TYPE_FAN
        )
        self.assertEqual(
            device_type_from_properties({"HeatingSwitch": 0, "Target_temperature": 80}),
            DEVICE_TYPE_KETTLE,
        )
        # LightSwitch wins: a device that works as a light keeps its light
        self.assertEqual(
            device_type_from_properties({"LightSwitch": 1, "powerstate": 1, "windspeed": 1}),
            DEVICE_TYPE_LIGHT,
        )
        # Partial signatures prove nothing (e.g. another appliance with a target temperature)
        self.assertIsNone(device_type_from_properties({"powerstate": 1}))
        self.assertIsNone(device_type_from_properties({"Target_temperature": 180}))
        self.assertIsNone(device_type_from_properties({}))

    def test_metadata_fallback(self) -> None:
        self.assertEqual(device_type_from_metadata({"categoryKey": "Fan"}), DEVICE_TYPE_FAN)
        self.assertEqual(
            device_type_from_metadata({"productName": "Bouilloire Électrique"}),
            DEVICE_TYPE_KETTLE,
        )
        self.assertEqual(device_type_from_metadata({"productName": "空气炸锅"}), DEVICE_TYPE_LIGHT)

    def test_resolution_order(self) -> None:
        fan_props = {"powerstate": 1, "windspeed": 1}
        # Properties win and confirm
        self.assertEqual(
            resolve_device_type((DEVICE_TYPE_KETTLE, False), None, {}, fan_props),
            (DEVICE_TYPE_FAN, True),
        )
        self.assertEqual(
            resolve_device_type((DEVICE_TYPE_FAN, True), None, {}, {"LightSwitch": 1}),
            (DEVICE_TYPE_LIGHT, True),
        )
        # A poll without proof keeps what the device already was
        self.assertEqual(
            resolve_device_type((DEVICE_TYPE_KETTLE, True), None, {}, {}),
            (DEVICE_TYPE_KETTLE, True),
        )
        # Then the registry, then the metadata, both unconfirmed
        self.assertEqual(
            resolve_device_type(None, DEVICE_TYPE_KETTLE, {"categoryKey": "fan"}, {}),
            (DEVICE_TYPE_KETTLE, False),
        )
        self.assertEqual(
            resolve_device_type(None, None, {"categoryKey": "fan"}, {}),
            (DEVICE_TYPE_FAN, False),
        )
        self.assertEqual(resolve_device_type(None, None, {}, {}), (DEVICE_TYPE_LIGHT, False))


class TestParsing(unittest.TestCase):
    def test_numbers_and_bools(self) -> None:
        self.assertEqual(to_number("42"), 42.0)
        self.assertIsNone(to_number(None))
        self.assertIsNone(to_number("nan"))
        self.assertIsNone(to_number("inf"))
        self.assertEqual(to_int("2.6"), 3)
        self.assertFalse(to_bool("0"))
        self.assertTrue(to_bool(1))
        self.assertTrue(to_bool("on"))
        self.assertIsNone(to_bool(None))
        self.assertIsNone(to_bool("garbage"))

    def test_struct_from_dict_or_json(self) -> None:
        self.assertEqual(to_struct({"Hue": 1}), {"Hue": 1})
        self.assertEqual(to_struct('{"Hue": 1}'), {"Hue": 1})
        self.assertIsNone(to_struct("not json"))
        self.assertIsNone(to_struct("[1, 2]"))
        self.assertIsNone(to_struct(None))

    def test_brightness_round_trip_is_lossless(self) -> None:
        for aigo in range(1, 101):
            ha = AigostarLight._aigo_to_ha_brightness(aigo)
            self.assertEqual(AigostarLight._ha_to_aigo_brightness(ha), aigo)
        self.assertEqual(AigostarLight._ha_to_aigo_brightness(255), 100)
        self.assertEqual(AigostarLight._ha_to_aigo_brightness(0), 1)


class TestLightColor(unittest.IsolatedAsyncioTestCase):
    async def test_color_support_is_detected_per_device(self) -> None:
        cloud = FakeCloud(
            [
                {"iotId": "rgb", "nickName": "Sofa", "status": 1},
                {"iotId": "white", "nickName": "Hall", "status": 1},
                {"iotId": "offline", "nickName": "Bath", "status": 3},
            ],
            {"rgb": dict(RGB_PROPS), "white": dict(WHITE_PROPS)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            lights = await async_setup_platform(hass, entry, coord, setup_lights)

            rgb, white, offline = lights["rgb"], lights["white"], lights["offline"]
            self.assertEqual(rgb._attr_supported_color_modes, {ColorMode.COLOR_TEMP, ColorMode.HS})
            self.assertEqual(rgb.color_mode, ColorMode.HS)
            self.assertEqual(rgb.hs_color, (120.0, 100.0))
            self.assertIsNone(rgb.color_temp_kelvin)
            self.assertEqual(rgb.brightness, AigostarLight._aigo_to_ha_brightness(51))

            self.assertEqual(white._attr_supported_color_modes, {ColorMode.COLOR_TEMP})
            self.assertEqual(white.color_mode, ColorMode.COLOR_TEMP)
            self.assertIsNone(white.hs_color)
            self.assertEqual(white.color_temp_kelvin, 4600)

            # Offline bulbs start white-only and upgrade once they report HSVColor
            self.assertEqual(offline._attr_supported_color_modes, {ColorMode.COLOR_TEMP})
            cloud.devices[2]["status"] = 1
            cloud.props["offline"] = dict(RGB_PROPS, HSVColor='{"Hue": 10, "Saturation": 50, "Value": 100}')
            await coord.async_refresh()
            self.assertIn(ColorMode.HS, offline._attr_supported_color_modes)
            self.assertEqual(offline.hs_color, (10.0, 50.0))
            self.assertEqual(offline.brightness, 255)

            # A later snapshot without HSVColor never retracts colour support
            cloud.props["offline"] = dict(WHITE_PROPS)
            await coord.async_refresh()
            self.assertIn(ColorMode.HS, offline._attr_supported_color_modes)
            self.assertEqual(offline.color_mode, ColorMode.COLOR_TEMP)

    async def test_turn_on_payloads(self) -> None:
        cloud = FakeCloud(
            [
                {"iotId": "rgb", "status": 1},
                {"iotId": "white", "status": 1},
            ],
            {"rgb": dict(RGB_PROPS), "white": dict(WHITE_PROPS)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            rgb, white = lights["rgb"], lights["white"]

            await rgb.async_turn_on(hs_color=(240, 90), brightness=64)
            self.assertEqual(
                cloud.set_calls[-1],
                ("rgb", {
                    "LightSwitch": 1,
                    "HSVColor": {"Hue": 240, "Saturation": 90, "Value": 26},
                    "LightMode": 1,
                }),
            )
            self.assertEqual(rgb.hs_color, (240.0, 90.0))
            self.assertEqual(rgb.brightness, 64)

            # Brightness alone in colour mode rewrites HSVColor and keeps the hue
            await rgb.async_turn_on(brightness=200)
            self.assertEqual(
                cloud.set_calls[-1],
                ("rgb", {
                    "LightSwitch": 1,
                    "HSVColor": {"Hue": 240, "Saturation": 90, "Value": 79},
                    "LightMode": 1,
                }),
            )

            # Leaving colour mode carries the shown brightness over to white mode,
            # in a request of its own sent first
            await rgb.async_turn_on(color_temp_kelvin=3500)
            self.assertEqual(
                cloud.set_calls[-2:],
                [
                    ("rgb", {"LightSwitch": 1, "Brightness": 79}),
                    ("rgb", {"LightSwitch": 1, "ColorTemperature": 21, "LightMode": 0}),
                ],
            )
            self.assertEqual(rgb.brightness, 200)

            # Colour temperature alone in white mode does not touch brightness
            await rgb.async_turn_on(color_temp_kelvin=3500)
            self.assertEqual(
                cloud.set_calls[-1],
                ("rgb", {"LightSwitch": 1, "ColorTemperature": 21, "LightMode": 0}),
            )
            self.assertEqual(rgb.color_mode, ColorMode.COLOR_TEMP)
            self.assertEqual(rgb.color_temp_kelvin, 3500)
            self.assertIsNone(rgb.hs_color)

            # Brightness alone in white mode uses the plain Brightness property
            await rgb.async_turn_on(brightness=128)
            self.assertEqual(cloud.set_calls[-1], ("rgb", {"LightSwitch": 1, "Brightness": 51}))

            # A plain switch-on sends only the switch, as before
            await white.async_turn_on()
            self.assertEqual(cloud.set_calls[-1], ("white", {"LightSwitch": 1}))

            # A white-only bulb never receives HSVColor
            await white.async_turn_on(hs_color=(0, 100), brightness=255)
            self.assertEqual(cloud.set_calls[-1], ("white", {"LightSwitch": 1, "Brightness": 100}))

    async def test_brightness_is_split_off_only_when_leaving_colour_mode(self) -> None:
        cloud = FakeCloud(
            [{"iotId": "rgb", "status": 1}, {"iotId": "white", "status": 1}],
            {"rgb": dict(RGB_PROPS), "white": dict(WHITE_PROPS)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            rgb, white = lights["rgb"], lights["white"]

            # Colour temperature and brightness together, from colour mode:
            # Brightness first
            await rgb.async_turn_on(color_temp_kelvin=6500, brightness=128)
            self.assertEqual(
                cloud.set_calls[-2:],
                [
                    ("rgb", {"LightSwitch": 1, "Brightness": 51}),
                    ("rgb", {"LightSwitch": 1, "ColorTemperature": 100, "LightMode": 0}),
                ],
            )
            self.assertEqual(rgb.color_mode, ColorMode.COLOR_TEMP)
            self.assertEqual(rgb.color_temp_kelvin, 6500)
            self.assertEqual(rgb.brightness, 128)

            # Already white: one request, as since v1.0.0
            await rgb.async_turn_on(color_temp_kelvin=2700, brightness=255)
            self.assertEqual(
                cloud.set_calls[-1],
                ("rgb", {
                    "LightSwitch": 1,
                    "ColorTemperature": 0,
                    "LightMode": 0,
                    "Brightness": 100,
                }),
            )

            # ... and on a white-only bulb
            before = len(cloud.set_calls)
            await white.async_turn_on(color_temp_kelvin=2700, brightness=255)
            self.assertEqual(
                cloud.set_calls[before:],
                [
                    ("white", {
                        "LightSwitch": 1,
                        "ColorTemperature": 0,
                        "LightMode": 0,
                        "Brightness": 100,
                    }),
                ],
            )

            # Every other command fits in one request too (rgb is white now)
            for light, kwargs in (
                (rgb, {"color_temp_kelvin": 3500}),
                (rgb, {"brightness": 128}),
                (rgb, {"hs_color": (30, 80), "brightness": 64}),
                (rgb, {"brightness": 200}),
                (rgb, {}),
                (white, {"color_temp_kelvin": 4000}),
                (white, {"brightness": 10}),
                (white, {}),
            ):
                before = len(cloud.set_calls)
                await light.async_turn_on(**kwargs)
                self.assertEqual(len(cloud.set_calls), before + 1, kwargs)

    async def test_bulb_off_in_colour_mode_comes_on_at_the_requested_brightness(self) -> None:
        # A "turn on dim" automation on a bulb last used in colour: the request
        # that switches it on already carries the requested brightness
        cloud = FakeCloud([{"iotId": "rgb", "status": 1}], {"rgb": dict(RGB_PROPS, LightSwitch=0)})
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            rgb = (await async_setup_platform(hass, entry, coord, setup_lights))["rgb"]
            self.assertFalse(rgb.is_on)
            self.assertEqual(rgb.color_mode, ColorMode.HS)

            await rgb.async_turn_on(color_temp_kelvin=2700, brightness=20)
            self.assertEqual(
                cloud.set_calls,
                [
                    ("rgb", {"LightSwitch": 1, "Brightness": 9}),
                    ("rgb", {"LightSwitch": 1, "ColorTemperature": 0, "LightMode": 0}),
                ],
            )
            self.assertTrue(rgb.is_on)
            self.assertEqual(rgb.color_mode, ColorMode.COLOR_TEMP)
            self.assertEqual(rgb.brightness, 20)

    async def _async_setup_slow_rgb(self, cloud: FakeCloud):
        """An RGB bulb in colour mode whose every request takes a cloud round trip.

        Returns the light and an event set when its first request is in flight.
        """
        hass, entry, coord = await async_setup_coordinator()
        rgb = (await async_setup_platform(hass, entry, coord, setup_lights))["rgb"]
        in_flight = asyncio.Event()

        async def round_trip(op, _args):
            if op == "set_properties":
                in_flight.set()
                await asyncio.sleep(0.05)

        cloud.before_call_hook = round_trip
        return rgb, in_flight

    async def test_switch_off_during_a_split_command_is_not_undone(self) -> None:
        cloud = FakeCloud([{"iotId": "rgb", "status": 1}], {"rgb": dict(RGB_PROPS)})
        with cloud:
            rgb, in_flight = await self._async_setup_slow_rgb(cloud)

            first = asyncio.create_task(rgb.async_turn_on(color_temp_kelvin=3500, brightness=20))
            await in_flight.wait()
            await rgb.async_turn_off()
            await first

            self.assertEqual(
                cloud.set_calls,
                [
                    ("rgb", {"LightSwitch": 1, "Brightness": 9}),
                    ("rgb", {"LightSwitch": 1, "ColorTemperature": 21, "LightMode": 0}),
                    ("rgb", {"LightSwitch": 0}),
                ],
            )
            self.assertFalse(rgb.is_on)

    async def test_colour_during_a_split_command_wins(self) -> None:
        cloud = FakeCloud([{"iotId": "rgb", "status": 1}], {"rgb": dict(RGB_PROPS)})
        with cloud:
            rgb, in_flight = await self._async_setup_slow_rgb(cloud)

            first = asyncio.create_task(rgb.async_turn_on(color_temp_kelvin=3500, brightness=20))
            await in_flight.wait()
            await rgb.async_turn_on(hs_color=(240, 90))
            await first

            # The colour is built from the brightness the first command set
            self.assertEqual(
                cloud.set_calls,
                [
                    ("rgb", {"LightSwitch": 1, "Brightness": 9}),
                    ("rgb", {"LightSwitch": 1, "ColorTemperature": 21, "LightMode": 0}),
                    ("rgb", {
                        "LightSwitch": 1,
                        "HSVColor": {"Hue": 240, "Saturation": 90, "Value": 9},
                        "LightMode": 1,
                    }),
                ],
            )
            self.assertEqual(rgb.color_mode, ColorMode.HS)
            self.assertEqual(rgb.hs_color, (240.0, 90.0))
            self.assertEqual(rgb.brightness, 20)

    async def test_failed_request_stops_the_command(self) -> None:
        offline = AlibabaIoTError(9201, {"code": 9201, "message": "device offline"})
        attempts: list[dict] = []

        cloud = FakeCloud([{"iotId": "rgb", "status": 1}], {"rgb": dict(RGB_PROPS)})
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            rgb = (await async_setup_platform(hass, entry, coord, setup_lights))["rgb"]

            def fail_on(prop):
                async def _set(iot_id, items, iot_token, *, base_url=None):
                    attempts.append(dict(items))
                    if prop in items:
                        raise offline
                return _set

            # The first request fails: the colour temperature request is never sent
            with patch.object(cloud, "set_properties", side_effect=fail_on("Brightness")):
                await rgb.async_turn_on(color_temp_kelvin=3500, brightness=128)
            self.assertEqual(len(attempts), 1)
            self.assertFalse(rgb.available)
            self.assertEqual(rgb.color_mode, ColorMode.HS)

            # Back online, then the second request fails: unavailable, and HA
            # does not claim a state the bulb may not have reached
            await coord.async_refresh()
            self.assertTrue(rgb.available)
            attempts.clear()
            with patch.object(cloud, "set_properties", side_effect=fail_on("LightMode")):
                await rgb.async_turn_on(color_temp_kelvin=3500, brightness=128)
            self.assertEqual(
                attempts,
                [
                    {"LightSwitch": 1, "Brightness": 51},
                    {"LightSwitch": 1, "ColorTemperature": 21, "LightMode": 0},
                ],
            )
            self.assertFalse(rgb.available)
            self.assertEqual(rgb.color_mode, ColorMode.HS)
            self.assertEqual(rgb.brightness, AigostarLight._aigo_to_ha_brightness(51))

            # If the bulb stays online and Request 2 fails with a non-offline API error
            # (e.g. 5092), Request 1's brightness/white-mode transition is reflected
            # locally while HomeAssistantError is raised to the caller.
            await coord.async_refresh()
            self.assertTrue(rgb.available)
            bad_prop = AlibabaIoTError(5092, {"code": 5092, "message": "property not found"})

            async def fail_second_non_offline(iot_id, items, iot_token, *, base_url=None):
                if "LightMode" in items:
                    raise bad_prop

            with patch.object(cloud, "set_properties", side_effect=fail_second_non_offline):
                with self.assertRaises(HomeAssistantError):
                    await rgb.async_turn_on(color_temp_kelvin=3500, brightness=128)
            self.assertTrue(rgb.available)
            self.assertTrue(rgb.is_on)
            self.assertEqual(rgb.brightness, 128)
            self.assertEqual(rgb.color_mode, ColorMode.COLOR_TEMP)

    async def test_unreadable_hsvcolor_does_not_prove_color(self) -> None:
        for unreadable in (None, "not json", {"Hue": None, "Saturation": 100}):
            cloud = FakeCloud(
                [{"iotId": "w", "status": 1}],
                {"w": dict(WHITE_PROPS, HSVColor=unreadable)},
            )
            with cloud:
                hass, entry, coord = await async_setup_coordinator()
                light = (await async_setup_platform(hass, entry, coord, setup_lights))["w"]
                self.assertEqual(light._attr_supported_color_modes, {ColorMode.COLOR_TEMP})
                await light.async_turn_on(hs_color=(0, 100), brightness=255)
                self.assertNotIn("HSVColor", cloud.set_calls[-1][1])

                # A readable HSVColor later still proves colour support
                cloud.props["w"]["HSVColor"] = {"Hue": 30, "Saturation": 80, "Value": 100}
                light._last_command_mono = None  # skip the post-command grace window
                await coord.async_refresh()
                self.assertIn(ColorMode.HS, light._attr_supported_color_modes)

    async def test_garbage_values_do_not_break_the_update(self) -> None:
        cloud = FakeCloud(
            [{"iotId": "rgb", "status": 1}],
            {"rgb": dict(RGB_PROPS)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            rgb = lights["rgb"]

            cloud.props["rgb"] = {
                "LightSwitch": "0",
                "Brightness": None,
                "LightMode": "nan",
                "HSVColor": "garbage",
            }
            await coord.async_refresh()
            self.assertTrue(rgb.available)
            self.assertFalse(rgb.is_on)
            self.assertEqual(rgb.color_mode, ColorMode.HS)  # unchanged
            self.assertEqual(rgb.hs_color, (120.0, 100.0))  # unchanged


class TestLightTypeParsing(unittest.TestCase):
    def test_known_values(self) -> None:
        self.assertFalse(light_type_color_support({"LightType": 0}))  # C
        self.assertFalse(light_type_color_support({"LightType": 1}))  # CW
        self.assertTrue(light_type_color_support({"LightType": 2}))  # RGB
        self.assertTrue(light_type_color_support({"LightType": 3}))  # RGBC
        self.assertTrue(light_type_color_support({"LightType": 4}))  # RGBCW
        # The cloud may send numbers as text or floats
        self.assertTrue(light_type_color_support({"LightType": "4"}))
        self.assertFalse(light_type_color_support({"LightType": 1.0}))

    def test_missing_or_unreadable_states_nothing(self) -> None:
        for props in (
            {},
            {"LightType": None},
            {"LightType": "garbage"},
            {"LightType": "nan"},
            {"LightType": 1.5},
            {"LightType": 5},
            {"LightType": -1},
            {"LightType": {"value": 4}},
        ):
            self.assertIsNone(light_type_color_support(props), props)

    def test_either_signal_grants_color(self) -> None:
        hsv = {"Hue": 30, "Saturation": 80, "Value": 100}
        self.assertTrue(detect_color_support({"LightType": 4}))
        self.assertTrue(detect_color_support({"LightType": 1, "HSVColor": hsv}))
        self.assertTrue(detect_color_support({"LightType": "garbage", "HSVColor": hsv}))
        self.assertTrue(detect_color_support({"LightType": 2, "HSVColor": None}))
        self.assertFalse(detect_color_support({"LightType": 1}))
        self.assertFalse(detect_color_support({"LightType": 0, "HSVColor": None}))
        self.assertFalse(detect_color_support(dict(WHITE_PROPS)))
        self.assertIsNone(detect_color_support({"HSVColor": None}))
        self.assertIsNone(detect_color_support({}))


class TestLightType(unittest.IsolatedAsyncioTestCase):
    async def test_light_type_decides_color_support(self) -> None:
        cloud = FakeCloud(
            [
                {"iotId": iot_id, "status": 1}
                for iot_id in ("c", "cw", "rgb", "rgbc", "rgbcw", "filament", "cw_hsv")
            ],
            {
                "c": dict(WHITE_PROPS, LightType=0),
                "cw": dict(WHITE_PROPS, LightType=1),
                "rgb": dict(WHITE_PROPS, LightType=2),
                "rgbc": dict(WHITE_PROPS, LightType=3),
                # A colour bulb only ever used in white mode: no HSVColor yet
                "rgbcw": dict(WHITE_PROPS, LightType="4"),
                "filament": dict(FILAMENT_PROPS),
                # A readable HSVColor still grants colour, whatever LightType says
                "cw_hsv": dict(RGB_PROPS, LightType=1),
            },
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            lights = await async_setup_platform(hass, entry, coord, setup_lights)

            for iot_id in ("rgb", "rgbc", "rgbcw"):
                self.assertEqual(lights[iot_id]._attr_supported_color_modes, WHITE_AND_COLOR, iot_id)
                self.assertEqual(lights[iot_id].color_mode, ColorMode.COLOR_TEMP, iot_id)
            # C keeps COLOR_TEMP too: dropping it is not proven safe on hardware
            for iot_id in ("c", "cw", "filament"):
                self.assertEqual(lights[iot_id]._attr_supported_color_modes, WHITE_ONLY, iot_id)
                self.assertEqual(lights[iot_id].color_mode, ColorMode.COLOR_TEMP, iot_id)
            # A wrong or default LightType must not hide colour a bulb proves it has
            self.assertEqual(lights["cw_hsv"]._attr_supported_color_modes, WHITE_AND_COLOR)
            self.assertEqual(lights["cw_hsv"].color_mode, ColorMode.HS)
            self.assertEqual(lights["cw_hsv"].hs_color, (120.0, 100.0))

            # The white-mode colour bulb accepts a colour right away
            await lights["rgbcw"].async_turn_on(hs_color=(240, 90), brightness=255)
            self.assertEqual(
                cloud.set_calls[-1],
                ("rgbcw", {
                    "LightSwitch": 1,
                    "HSVColor": {"Hue": 240, "Saturation": 90, "Value": 100},
                    "LightMode": 1,
                }),
            )
            self.assertEqual(lights["rgbcw"].color_mode, ColorMode.HS)

            # A CW bulb without HSVColor never receives it
            await lights["cw"].async_turn_on(hs_color=(0, 100), brightness=255)
            self.assertEqual(cloud.set_calls[-1], ("cw", {"LightSwitch": 1, "Brightness": 100}))

    async def test_unreadable_light_type_falls_back_to_hsvcolor(self) -> None:
        for unreadable in (None, "garbage", 9, 2.5):
            cloud = FakeCloud(
                [{"iotId": "rgb", "status": 1}, {"iotId": "white", "status": 1}],
                {
                    "rgb": dict(RGB_PROPS, LightType=unreadable),
                    "white": dict(WHITE_PROPS, LightType=unreadable),
                },
            )
            with cloud:
                hass, entry, coord = await async_setup_coordinator()
                lights = await async_setup_platform(hass, entry, coord, setup_lights)
                self.assertEqual(lights["rgb"]._attr_supported_color_modes, WHITE_AND_COLOR)
                self.assertEqual(lights["rgb"].color_mode, ColorMode.HS)
                self.assertEqual(lights["white"]._attr_supported_color_modes, WHITE_ONLY)

    async def test_color_support_is_never_retracted(self) -> None:
        cloud = FakeCloud([{"iotId": "b", "status": 1}], {"b": dict(RGB_PROPS)})
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            light = (await async_setup_platform(hass, entry, coord, setup_lights))["b"]
            # No LightType yet: the readable HSVColor grants colour
            self.assertEqual(light._attr_supported_color_modes, WHITE_AND_COLOR)
            self.assertEqual(light.color_mode, ColorMode.HS)

            # The bulb then reports LightType CW (or C): colour stays
            for light_type in (1, 0):
                cloud.props["b"] = dict(RGB_PROPS, LightType=light_type)
                await coord.async_refresh()
                self.assertEqual(light._attr_supported_color_modes, WHITE_AND_COLOR)
                self.assertEqual(light.color_mode, ColorMode.HS)

            # Not even a white snapshot that says CW takes it away
            cloud.props["b"] = dict(WHITE_PROPS, LightType=1)
            await coord.async_refresh()
            self.assertEqual(light._attr_supported_color_modes, WHITE_AND_COLOR)
            self.assertEqual(light.color_mode, ColorMode.COLOR_TEMP)

    async def test_light_type_grant_is_never_retracted(self) -> None:
        cloud = FakeCloud([{"iotId": "b", "status": 1}], {"b": dict(WHITE_PROPS, LightType=4)})
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            light = (await async_setup_platform(hass, entry, coord, setup_lights))["b"]
            self.assertEqual(light._attr_supported_color_modes, WHITE_AND_COLOR)

            for props in (dict(WHITE_PROPS), dict(WHITE_PROPS, LightType=1), dict(WHITE_PROPS, LightType=None)):
                cloud.props["b"] = props
                await coord.async_refresh()
                self.assertEqual(light._attr_supported_color_modes, WHITE_AND_COLOR, props)

    async def test_offline_color_bulb_upgrades_on_light_type(self) -> None:
        cloud = FakeCloud([{"iotId": "b", "status": 3}], {"b": dict(WHITE_PROPS, LightType=4)})
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            light = (await async_setup_platform(hass, entry, coord, setup_lights))["b"]
            self.assertEqual(light._attr_supported_color_modes, WHITE_ONLY)

            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            self.assertEqual(light._attr_supported_color_modes, WHITE_AND_COLOR)


class TestNotLights(unittest.IsolatedAsyncioTestCase):
    async def test_proven_fans_and_kettles_lose_their_old_light(self) -> None:
        cloud = FakeCloud(
            [
                {"iotId": "bulb", "status": 1},
                {"iotId": "fan1", "categoryKey": "fan", "status": 3},
                {"iotId": "kettle1", "status": 1},
                {"iotId": "mystery", "status": 3},
            ],
            {
                "bulb": dict(WHITE_PROPS),
                "kettle1": {"HeatingSwitch": 0, "temperature": 20, "Target_temperature": 80},
            },
        )
        with cloud:
            hass = HomeAssistant()
            registry = er.async_get(hass)
            # v2.0.5 created a light entity for every device, fans and kettles included
            for iot_id in ("bulb", "fan1", "kettle1", "mystery"):
                registry.add("light", DOMAIN, iot_id)

            hass, entry, coord = await async_setup_coordinator(hass)
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            self.assertIsNotNone(registry.async_get_entity_id("light", DOMAIN, "bulb"))
            # The kettle proved what it is: its old light goes
            self.assertIsNone(registry.async_get_entity_id("light", DOMAIN, "kettle1"))
            # The offline fan keeps the light it had until it proves otherwise:
            # its category alone deletes nothing
            self.assertEqual(set(lights), {"bulb", "mystery", "fan1"})
            self.assertIsNotNone(registry.async_get_entity_id("light", DOMAIN, "fan1"))

            # Both offline devices report: the fan is confirmed, "mystery" turns out a fan too
            cloud.devices[1]["status"] = 1
            cloud.devices[3]["status"] = 1
            cloud.props["fan1"] = {"powerstate": 0, "windspeed": 1, "mode": 0}
            cloud.props["mystery"] = {"powerstate": 0, "windspeed": 1, "mode": 0}
            await coord.async_refresh()
            self.assertEqual(coord.data["mystery"].device_type, DEVICE_TYPE_FAN)
            self.assertIsNone(registry.async_get_entity_id("light", DOMAIN, "fan1"))
            self.assertIsNone(registry.async_get_entity_id("light", DOMAIN, "mystery"))

    async def test_light_with_a_fan_category_keeps_its_light(self) -> None:
        cloud = FakeCloud(
            [{"iotId": "odd", "categoryKey": "fan", "status": 3}],
            {"odd": dict(WHITE_PROPS)},
        )
        with cloud:
            hass = HomeAssistant()
            registry = er.async_get(hass)
            registry.add("light", DOMAIN, "odd")
            hass, entry, coord = await async_setup_coordinator(hass)
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            # Offline: the registered light wins over the "fan" category
            self.assertEqual(set(lights), {"odd"})

            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            self.assertEqual(coord.data["odd"].device_type, DEVICE_TYPE_LIGHT)
            self.assertEqual(set(lights.refresh()), {"odd"})
            self.assertIsNotNone(registry.async_get_entity_id("light", DOMAIN, "odd"))

    async def test_offline_kettle_keeps_its_type_across_restarts(self) -> None:
        # Localized name, no category: nothing in the metadata says "kettle"
        cloud = FakeCloud([{"iotId": "k", "productName": "Bollitore", "status": 3}], {})
        with cloud:
            hass = HomeAssistant()
            er.async_get(hass).add("water_heater", DOMAIN, "k")
            hass, entry, coord = await async_setup_coordinator(hass)
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            self.assertEqual(coord.data["k"].device_type, DEVICE_TYPE_KETTLE)
            self.assertEqual(lights, {})


if __name__ == "__main__":
    unittest.main()
