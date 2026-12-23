"""Tests for Aigostar smart fans (fan + auto-off timer + key beep)."""
from __future__ import annotations

import unittest

from tests.fake_cloud import FakeCloud, async_setup_coordinator, async_setup_platform

from custom_components.aigostar.fan import async_setup_entry as setup_fans  # noqa: E402
from custom_components.aigostar.light import async_setup_entry as setup_lights  # noqa: E402
from custom_components.aigostar.number import async_setup_entry as setup_numbers  # noqa: E402
from custom_components.aigostar.switch import async_setup_entry as setup_switches  # noqa: E402

FAN_PROPS = {
    "powerstate": 1,
    "windspeed": 2,
    "mode": 1,
    "angleAutoLROnOff": 0,
    "appointmentClosingTime": 3,
    "buzzerSwitch": 1,
    "CuTemperature": 31,
}


def _fan_cloud() -> FakeCloud:
    return FakeCloud(
        [{"iotId": "fan", "nickName": "Tower", "categoryKey": "fan", "status": 1}],
        {"fan": dict(FAN_PROPS)},
    )


class TestFan(unittest.IsolatedAsyncioTestCase):
    async def _setup(self, cloud: FakeCloud):
        hass, entry, coord = await async_setup_coordinator()
        fans = await async_setup_platform(hass, entry, coord, setup_fans)
        numbers = await async_setup_platform(hass, entry, coord, setup_numbers)
        switches = await async_setup_platform(hass, entry, coord, setup_switches)
        lights = await async_setup_platform(hass, entry, coord, setup_lights)
        return coord, fans, numbers, switches, lights

    async def test_entities_and_state(self) -> None:
        with _fan_cloud() as cloud:
            coord, fans, numbers, switches, lights = await self._setup(cloud)

            self.assertEqual(set(fans), {"fan"})
            self.assertEqual(set(numbers), {"fan_timer"})
            self.assertEqual(set(switches), {"fan_buzzer"})
            self.assertEqual(lights, {})

            fan = fans["fan"]
            self.assertTrue(fan.is_on)
            self.assertEqual(fan.percentage, 66)
            self.assertEqual(fan.preset_mode, "natural")
            self.assertFalse(fan.oscillating)
            self.assertEqual(numbers["fan_timer"].native_value, 3)
            self.assertTrue(switches["fan_buzzer"].is_on)
            self.assertEqual(switches["fan_buzzer"]._attr_entity_category, "config")

    async def test_commands(self) -> None:
        with _fan_cloud() as cloud:
            coord, fans, numbers, switches, _ = await self._setup(cloud)
            fan = fans["fan"]

            # 0 % is a single power-off command, not off + speed
            await fan.async_set_percentage(0)
            self.assertEqual(cloud.set_calls, [("fan", {"powerstate": 0})])
            self.assertEqual(fan.percentage, 0)

            await fan.async_turn_on(percentage=0)
            self.assertEqual(cloud.set_calls[-1], ("fan", {"powerstate": 0}))
            self.assertEqual(len(cloud.set_calls), 2)

            # Setting a speed on a fan that is off also switches it on
            await fan.async_set_percentage(34)
            self.assertEqual(cloud.set_calls[-1], ("fan", {"windspeed": 2, "powerstate": 1}))
            self.assertEqual(fan.percentage, 66)

            # ...and so does setting a speed on a fan we believe is on (the
            # auto-off timer may have stopped it since the last poll)
            await fan.async_set_percentage(100)
            self.assertEqual(cloud.set_calls[-1], ("fan", {"windspeed": 3, "powerstate": 1}))

            await fan.async_turn_on(percentage=100, preset_mode="sleep")
            self.assertEqual(
                cloud.set_calls[-1],
                ("fan", {"powerstate": 1, "windspeed": 3, "mode": 2}),
            )
            self.assertEqual(fan.preset_mode, "sleep")

            await fan.async_set_preset_mode("normal")
            self.assertEqual(cloud.set_calls[-1], ("fan", {"mode": 0}))

            await fan.async_oscillate(True)
            self.assertEqual(cloud.set_calls[-1], ("fan", {"angleAutoLROnOff": 1}))
            self.assertTrue(fan.oscillating)

            await numbers["fan_timer"].async_set_native_value(2.4)
            self.assertEqual(cloud.set_calls[-1], ("fan", {"appointmentClosingTime": 2}))
            await numbers["fan_timer"].async_set_native_value(30)
            self.assertEqual(cloud.set_calls[-1], ("fan", {"appointmentClosingTime": 24}))

            await switches["fan_buzzer"].async_turn_off()
            self.assertEqual(cloud.set_calls[-1], ("fan", {"buzzerSwitch": 0}))
            self.assertFalse(switches["fan_buzzer"].is_on)

    async def test_longer_grace_window_after_a_command(self) -> None:
        with _fan_cloud() as cloud:
            coord, fans, numbers, switches, _ = await self._setup(cloud)
            fan = fans["fan"]

            await fan.async_turn_off()
            # 5 s later the cloud still reports the fan on: keep our state
            fan._last_command_mono -= 5
            await coord.async_refresh()
            self.assertFalse(fan.is_on)

            # After the 12 s fan window the cloud is trusted again
            fan._last_command_mono -= 8
            await coord.async_refresh()
            self.assertTrue(fan.is_on)

    async def test_garbage_values_are_ignored(self) -> None:
        with _fan_cloud() as cloud:
            coord, fans, numbers, *_ = await self._setup(cloud)
            cloud.props["fan"] = {
                "powerstate": None,
                "windspeed": 7,
                "mode": "x",
                "appointmentClosingTime": None,
            }
            await coord.async_refresh()
            fan = fans["fan"]
            self.assertTrue(fan.available)
            self.assertTrue(fan.is_on)
            self.assertEqual(fan.percentage, 66)
            self.assertEqual(fan.preset_mode, "natural")
            self.assertEqual(numbers["fan_timer"].native_value, 3)

    async def test_timer_readings_are_clamped(self) -> None:
        with _fan_cloud() as cloud:
            coord, fans, numbers, *_ = await self._setup(cloud)
            for reported, shown in ((30, 24), (-2, 0), (5, 5)):
                cloud.props["fan"]["appointmentClosingTime"] = reported
                await coord.async_refresh()
                self.assertEqual(numbers["fan_timer"].native_value, shown, reported)


if __name__ == "__main__":
    unittest.main()
