"""Lights whose TSL names the switch, brightness and colour temperature in lower camelCase."""
from __future__ import annotations

import unittest

from tests.fake_cloud import FakeCloud, async_setup_coordinator, async_setup_platform
from tests.test_device_types import _registered, _setup_all

from custom_components.aigostar.const import (  # noqa: E402
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_KETTLE,
    DEVICE_TYPE_LIGHT,
)
from custom_components.aigostar.devices import (  # noqa: E402
    device_type_from_properties,
    resolve_device_type,
)
from custom_components.aigostar.light import (  # noqa: E402
    AigostarLight,
    async_setup_entry as setup_lights,
    light_property_names,
)
from homeassistant.components.light import ColorMode  # noqa: E402

TG7100C_NAMES = {
    "LightSwitch": "LightSwitch",
    "Brightness": "Brightness",
    "ColorTemperature": "ColorTemperature",
    "LightMode": "LightMode",
}
LOWER_CAMEL_NAMES = {
    "LightSwitch": "powerstate",
    "Brightness": "brightness",
    "ColorTemperature": "colorTemperature",
    "LightMode": None,
}
# The Bluetooth Mesh "Downlight RGB CCT" (a1uh0UxUu3Z), shaped after its real
# TSL: lower-camelCase switch, brightness and colour temperature, the TG7100C
# HSVColor and LightMode, and a "mode" scene selector that must never be written.
DOWNLIGHT_META = {"netType": "NET_BT", "productKey": "a1uh0UxUu3Z", "productName": "Downlight RGB CCT"}
DOWNLIGHT_PROPS = {
    "powerstate": 1,
    "brightness": 75,
    "colorTemperature": 30,
    "LightMode": 1,
    "HSVColor": {"Hue": 120, "Saturation": 100, "Value": 75},
    "mode": 0,
}
# A Wi-Fi bulb with lower-camelCase names, used in white mode only
WIFI_LC_META = {"netType": "NET_WIFI", "productKey": "a1tgw5jbxTS"}
WIFI_LC_PROPS = {"powerstate": 0, "brightness": 100, "colorTemperature": 50}
# A made-up fan model with a display-brightness property and another speed
# identifier: it has the lower-camelCase light's switch and brightness
DIMMABLE_FAN_PROPS = {"powerstate": 1, "brightness": 2, "fanSpeed": 3}


class TestClassification(unittest.TestCase):
    def test_lower_camel_light_is_a_light(self) -> None:
        self.assertEqual(device_type_from_properties(DOWNLIGHT_PROPS), DEVICE_TYPE_LIGHT)
        self.assertEqual(device_type_from_properties(WIFI_LC_PROPS), DEVICE_TYPE_LIGHT)
        self.assertEqual(
            resolve_device_type(None, None, DOWNLIGHT_META, DOWNLIGHT_PROPS),
            (DEVICE_TYPE_LIGHT, True),
        )

    def test_dimmable_only_lower_camel_light_is_not_proven(self) -> None:
        # powerstate and brightness alone could be a fan with a display brightness
        dimmable = {"powerstate": 1, "brightness": 1}
        self.assertIsNone(device_type_from_properties(dimmable))
        # Such a light is still a light through the metadata, just unconfirmed
        self.assertEqual(
            resolve_device_type(None, None, DOWNLIGHT_META, dimmable), (DEVICE_TYPE_LIGHT, False)
        )

    def test_fan_with_display_brightness_stays_a_fan(self) -> None:
        # Another fan model: no windspeed, a display-brightness property
        self.assertIsNone(device_type_from_properties(DIMMABLE_FAN_PROPS))
        self.assertEqual(
            resolve_device_type(None, None, {"categoryKey": "fan"}, DIMMABLE_FAN_PROPS),
            (DEVICE_TYPE_FAN, False),
        )
        self.assertEqual(
            resolve_device_type((DEVICE_TYPE_FAN, False), None, {"categoryKey": "fan"}, DIMMABLE_FAN_PROPS),
            (DEVICE_TYPE_FAN, False),
        )

    def test_fan_and_kettle_signatures_come_first(self) -> None:
        # The fan's switch is powerstate too: powerstate alone proves nothing
        self.assertIsNone(device_type_from_properties({"powerstate": 1}))
        self.assertIsNone(device_type_from_properties({"brightness": 1}))
        self.assertEqual(
            device_type_from_properties(dict(WIFI_LC_PROPS, windspeed=2)), DEVICE_TYPE_FAN
        )
        self.assertEqual(
            device_type_from_properties(
                dict(WIFI_LC_PROPS, HeatingSwitch=0, Target_temperature=80)
            ),
            DEVICE_TYPE_KETTLE,
        )


class TestFanWithDisplayBrightness(unittest.IsolatedAsyncioTestCase):
    async def test_fan_keeps_its_entities(self) -> None:
        # Offline at first, so its category makes it a fan; online, its
        # properties prove nothing, so it stays one and loses nothing
        cloud = FakeCloud(
            [{"iotId": "f", "categoryKey": "fan", "status": 3}], {"f": dict(DIMMABLE_FAN_PROPS)}
        )
        with cloud:
            hass, coord, platforms = await _setup_all()
            fan_entities = {"fan.f", "number.f_timer", "switch.f_buzzer"}
            self.assertEqual(_registered(hass), fan_entities)

            cloud.devices[0]["status"] = 1
            await coord.async_refresh()
            for platform in platforms.values():
                platform.refresh()
            self.assertEqual(coord.data["f"].device_type, DEVICE_TYPE_FAN)
            self.assertFalse(coord.data["f"].type_confirmed)
            self.assertEqual(_registered(hass), fan_entities)
            self.assertEqual(platforms["light"], {})


class TestPropertyNames(unittest.TestCase):
    def test_defaults(self) -> None:
        self.assertEqual(light_property_names(set()), TG7100C_NAMES)
        self.assertEqual(light_property_names(set(), "NET_WIFI"), TG7100C_NAMES)
        # A Bluetooth Mesh device that has not reported yet
        self.assertEqual(light_property_names(set(), "NET_BT"), LOWER_CAMEL_NAMES)
        self.assertEqual(light_property_names(set(), " net_bt "), LOWER_CAMEL_NAMES)

    def test_reported_names_win(self) -> None:
        self.assertEqual(light_property_names({"LightSwitch", "Brightness"}), TG7100C_NAMES)
        # Whatever the netType says
        self.assertEqual(light_property_names({"LightSwitch"}, "NET_BT"), TG7100C_NAMES)
        self.assertEqual(light_property_names({"powerstate"}, "NET_WIFI"), LOWER_CAMEL_NAMES)
        self.assertEqual(
            light_property_names(set(DOWNLIGHT_PROPS), "NET_BT"),
            dict(LOWER_CAMEL_NAMES, LightMode="LightMode"),
        )
        # The TG7100C name wins when a light reports both
        self.assertEqual(
            light_property_names({"LightSwitch", "powerstate", "Brightness", "brightness"}),
            TG7100C_NAMES,
        )

    def test_each_role_resolves_on_its_own(self) -> None:
        # Roles not reported follow the switch
        self.assertEqual(
            light_property_names({"powerstate", "Brightness"}),
            dict(LOWER_CAMEL_NAMES, Brightness="Brightness"),
        )
        self.assertEqual(
            light_property_names({"LightSwitch", "colorTemperature"}, "NET_BT"),
            dict(TG7100C_NAMES, ColorTemperature="colorTemperature"),
        )

    def test_scene_mode_is_never_the_light_mode(self) -> None:
        for reported in ({"powerstate", "mode"}, set(DOWNLIGHT_PROPS)):
            self.assertNotIn("mode", light_property_names(reported, "NET_BT").values())


class TestLowerCamelLights(unittest.IsolatedAsyncioTestCase):
    async def test_mesh_downlight(self) -> None:
        cloud = FakeCloud(
            [dict(DOWNLIGHT_META, iotId="down", status=1)],
            {"down": dict(DOWNLIGHT_PROPS)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            self.assertEqual(coord.data["down"].device_type, DEVICE_TYPE_LIGHT)
            self.assertTrue(coord.data["down"].type_confirmed)
            light = (await async_setup_platform(hass, entry, coord, setup_lights))["down"]

            # Unique_id unchanged: the plain iotId, as for every light
            self.assertEqual(light._attr_unique_id, "down")
            self.assertTrue(light.is_on)
            self.assertEqual(light._attr_supported_color_modes, {ColorMode.COLOR_TEMP, ColorMode.HS})
            self.assertEqual(light.color_mode, ColorMode.HS)
            self.assertEqual(light.hs_color, (120.0, 100.0))
            self.assertEqual(light.brightness, AigostarLight._aigo_to_ha_brightness(75))

            await light.async_turn_off()
            self.assertEqual(cloud.set_calls[-1], ("down", {"powerstate": 0}))
            self.assertFalse(light.is_on)

            await light.async_turn_on(hs_color=(240, 90), brightness=255)
            self.assertEqual(
                cloud.set_calls[-1],
                ("down", {
                    "powerstate": 1,
                    "HSVColor": {"Hue": 240, "Saturation": 90, "Value": 100},
                    "LightMode": 1,
                }),
            )

            sent_before = len(cloud.set_calls)
            await light.async_turn_on(color_temp_kelvin=3500)
            # One request, or several when the white-mode brightness travels apart
            sent: dict = {}
            for iot_id, items in cloud.set_calls[sent_before:]:
                self.assertEqual(iot_id, "down")
                sent.update(items)
            self.assertEqual(
                ("down", sent),
                ("down", {
                    "powerstate": 1,
                    "colorTemperature": 21,
                    "LightMode": 0,
                    "brightness": 100,
                }),
            )

            await light.async_turn_on(brightness=128)
            self.assertEqual(cloud.set_calls[-1], ("down", {"powerstate": 1, "brightness": 51}))

            for _, items in cloud.set_calls:
                self.assertNotIn("mode", items)
                self.assertNotIn("LightSwitch", items)

            # A white-mode snapshot is read through the lower-camelCase names
            cloud.props["down"] = dict(
                DOWNLIGHT_PROPS, powerstate=0, LightMode=0, brightness=40, colorTemperature=100
            )
            light._last_command_mono = None  # skip the post-command grace window
            await coord.async_refresh()
            self.assertFalse(light.is_on)
            self.assertEqual(light.color_mode, ColorMode.COLOR_TEMP)
            self.assertEqual(light.color_temp_kelvin, 6500)
            self.assertEqual(light.brightness, AigostarLight._aigo_to_ha_brightness(40))
            # Colour support is never retracted
            self.assertIn(ColorMode.HS, light._attr_supported_color_modes)

    async def test_downlight_used_in_white_mode_only_offers_colour(self) -> None:
        # The downlight's TSL has no LightType, and a downlight never switched to
        # colour has no HSVColor in its shadow: its productKey grants colour.
        white_shadow = {
            "powerstate": 1,
            "brightness": 50,
            "colorTemperature": 0,
            "LightMode": 0,
            "mode": 0,
        }
        cloud = FakeCloud(
            [
                dict(DOWNLIGHT_META, iotId="down", status=1),
                # Another mesh light with the same shadow but no pinned productKey
                dict(DOWNLIGHT_META, iotId="other", productKey="pk_other_mesh", status=1),
            ],
            {"down": dict(white_shadow), "other": dict(white_shadow)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            light = lights["down"]
            self.assertEqual(light._attr_supported_color_modes, {ColorMode.COLOR_TEMP, ColorMode.HS})
            self.assertEqual(light.color_mode, ColorMode.COLOR_TEMP)
            self.assertEqual(light.color_temp_kelvin, 2700)
            self.assertIsNone(light.hs_color)
            # Without the pin, colour still waits for an HSVColor or a colour LightType
            self.assertEqual(lights["other"]._attr_supported_color_modes, {ColorMode.COLOR_TEMP})

            sent_before = len(cloud.set_calls)
            await light.async_turn_on(hs_color=(30, 80))
            sent: dict = {}
            for iot_id, items in cloud.set_calls[sent_before:]:
                self.assertEqual(iot_id, "down")
                sent.update(items)
            self.assertEqual(
                sent,
                {
                    "powerstate": 1,
                    "HSVColor": {"Hue": 30, "Saturation": 80, "Value": 50},
                    "LightMode": 1,
                },
            )
            self.assertEqual(light.color_mode, ColorMode.HS)
            self.assertEqual(light.hs_color, (30.0, 80.0))

            # Another white-mode poll does not take colour away
            light._last_command_mono = None
            await coord.async_refresh()
            self.assertEqual(light.color_mode, ColorMode.COLOR_TEMP)
            self.assertIn(ColorMode.HS, light._attr_supported_color_modes)

    async def test_wifi_bulb_without_light_mode(self) -> None:
        cloud = FakeCloud(
            [dict(WIFI_LC_META, iotId="a60", status=1)],
            {"a60": dict(WIFI_LC_PROPS)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            light = (await async_setup_platform(hass, entry, coord, setup_lights))["a60"]
            self.assertFalse(light.is_on)
            self.assertEqual(light.color_temp_kelvin, 4600)
            self.assertEqual(light._attr_supported_color_modes, {ColorMode.COLOR_TEMP})

            # No LightMode reported: none is sent
            await light.async_turn_on(color_temp_kelvin=6500)
            self.assertEqual(cloud.set_calls[-1], ("a60", {"powerstate": 1, "colorTemperature": 100}))

            # A partial snapshot does not make it forget its names
            cloud.props["a60"] = {"brightness": 10}
            light._last_command_mono = None
            await coord.async_refresh()
            await light.async_turn_off()
            self.assertEqual(cloud.set_calls[-1], ("a60", {"powerstate": 0}))

            # Once it reports LightMode, LightMode is sent
            cloud.props["a60"] = dict(WIFI_LC_PROPS, LightMode=0)
            light._last_command_mono = None
            await coord.async_refresh()
            await light.async_turn_on(color_temp_kelvin=2700)
            self.assertEqual(
                cloud.set_calls[-1],
                ("a60", {"powerstate": 1, "colorTemperature": 0, "LightMode": 0}),
            )

    async def test_names_before_the_first_report(self) -> None:
        # Offline at start: nothing reported yet, the netType decides
        cloud = FakeCloud(
            [
                dict(DOWNLIGHT_META, iotId="down", status=3),
                {"iotId": "bulb", "netType": "NET_WIFI", "status": 3},
            ],
            {},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            lights = await async_setup_platform(hass, entry, coord, setup_lights)
            self.assertEqual(set(lights), {"down", "bulb"})
            # The downlight's productKey grants colour before any report
            self.assertEqual(
                lights["down"]._attr_supported_color_modes, {ColorMode.COLOR_TEMP, ColorMode.HS}
            )
            self.assertEqual(lights["bulb"]._attr_supported_color_modes, {ColorMode.COLOR_TEMP})

            await lights["down"].async_turn_on(color_temp_kelvin=6500)
            self.assertEqual(cloud.set_calls[-1], ("down", {"powerstate": 1, "colorTemperature": 100}))
            await lights["bulb"].async_turn_on(color_temp_kelvin=6500)
            self.assertEqual(
                cloud.set_calls[-1],
                ("bulb", {"LightSwitch": 1, "ColorTemperature": 100, "LightMode": 0}),
            )

    async def test_lone_light_mode_is_not_sent_to_a_light_without_it(self) -> None:
        cloud = FakeCloud(
            [dict(WIFI_LC_META, iotId="a60", status=1)],
            {"a60": dict(WIFI_LC_PROPS)},
        )
        with cloud:
            hass, entry, coord = await async_setup_coordinator()
            light = (await async_setup_platform(hass, entry, coord, setup_lights))["a60"]
            self.assertTrue(await light._async_send({"LightMode": 0}))
            self.assertEqual(cloud.set_calls, [])


if __name__ == "__main__":
    unittest.main()
