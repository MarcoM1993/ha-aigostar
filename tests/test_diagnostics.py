"""Tests for the diagnostics download and the TSL API call."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from tests.fake_cloud import FakeCloud, async_setup_coordinator

from custom_components.aigostar.alibaba_api import (  # noqa: E402
    AlibabaIoTError,
    get_thing_tsl_sync,
)
from custom_components.aigostar.diagnostics import (  # noqa: E402
    REDACTED,
    async_get_config_entry_diagnostics,
)

BULB_TSL = {
    "profile": {"productKey": "pk_bulb"},
    "properties": [
        {"identifier": "LightSwitch", "dataType": {"type": "bool"}},
        {"identifier": "WIFI_AP_BSSID", "dataType": {"type": "text"}},
    ],
}


def _device(iot_id: str, product_key: str, nick: str, status: int) -> dict:
    return {
        "iotId": iot_id,
        "deviceName": f"dn_{iot_id}",
        "nickName": nick,
        "identityAlias": "owner@example.com",
        "productKey": product_key,
        "productName": f"name_{product_key}",
        "categoryKey": f"cat_{product_key}",
        "nodeType": "DEVICE",
        "status": status,
    }


class TestDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.cloud = FakeCloud(
            [
                _device("bulb_a", "pk_bulb", "Kitchen", 1),
                _device("bulb_b", "pk_bulb", "Hall", 1),
                _device("strip", "pk_strip", "Shelf", 3),
                _device("denied", "pk_bulb", "Bedroom", 1),
            ],
            {
                "bulb_a": {"LightSwitch": 1, "WIFI_AP_BSSID": "aa:bb:cc:dd:ee:ff"},
                "bulb_b": {"LightSwitch": 0},
                "strip": {"powerstate": 1, "Brightness": 40},
            },
        )
        self.cloud.tsl = {"pk_bulb": BULB_TSL}
        self.cloud.tsl_errors = {
            "pk_strip": AlibabaIoTError(
                460, {"code": 460, "message": "request parameter error", "localizedMsg": "bad"}
            ),
        }
        self.cloud.get_errors = {
            "denied": AlibabaIoTError(
                5092, {"code": 5092, "message": "property not found", "localizedMsg": "x"}
            ),
        }
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)
        self.hass, self.entry, _ = await async_setup_coordinator()

    async def test_tsl_is_read_once_per_product(self) -> None:
        diag = await async_get_config_entry_diagnostics(self.hass, self.entry)

        self.assertEqual(len(self.cloud.tsl_calls), 2)
        self.assertEqual(set(diag["products"]), {"pk_bulb", "pk_strip"})
        bulb = diag["products"]["pk_bulb"]
        self.assertEqual(bulb["productName"], "name_pk_bulb")
        self.assertEqual(bulb["categoryKey"], "cat_pk_bulb")
        # The TSL only describes the properties: their identifiers stay readable
        self.assertEqual(bulb["tsl"], BULB_TSL)
        self.assertEqual(
            diag["products"]["pk_strip"]["tsl_error"],
            {"code": 460, "message": "request parameter error", "localized_message": "bad"},
        )

    async def test_devices_carry_properties_and_errors(self) -> None:
        diag = await async_get_config_entry_diagnostics(self.hass, self.entry)
        self.assertEqual(len(diag["devices"]), 4)

        # An offline device is read too: the cloud answers with its cached shadow
        strip = next(d for d in diag["devices"] if d["metadata"]["productKey"] == "pk_strip")
        self.assertFalse(strip["online"])
        self.assertEqual(strip["polled_properties"], {})
        self.assertEqual(strip["cloud_properties"], {"powerstate": 1, "Brightness": 40})
        self.assertEqual(strip["device_type"], "light")
        self.assertFalse(strip["type_confirmed"])

        errors = [d for d in diag["devices"] if "cloud_properties_error" in d]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["cloud_properties_error"]["code"], 5092)
        self.assertNotIn("cloud_properties", errors[0])

    async def test_identifying_data_is_redacted(self) -> None:
        diag = await async_get_config_entry_diagnostics(self.hass, self.entry)
        dumped = json.dumps(diag)

        for secret in (
            "bulb_a", "dn_bulb_a", "Kitchen", "owner@example.com",
            "aa:bb:cc:dd:ee:ff", "u@example.com",
        ):
            self.assertNotIn(secret, dumped)

        first = next(d for d in diag["devices"] if d["metadata"]["status"] == 1)
        for key in ("iotId", "deviceName", "nickName", "identityAlias"):
            self.assertEqual(first["metadata"][key], REDACTED)
        for key in ("productKey", "productName", "categoryKey", "nodeType", "status"):
            self.assertNotEqual(first["metadata"][key], REDACTED)
        with_bssid = next(
            d for d in diag["devices"] if "WIFI_AP_BSSID" in d.get("cloud_properties", {})
        )
        self.assertEqual(with_bssid["cloud_properties"]["WIFI_AP_BSSID"], REDACTED)
        self.assertEqual(with_bssid["polled_properties"]["WIFI_AP_BSSID"], REDACTED)
        self.assertEqual(with_bssid["cloud_properties"]["LightSwitch"], 1)


class TestThingTslApi(unittest.TestCase):
    CALL = "custom_components.aigostar.alibaba_api._call_sync"

    def test_falls_back_to_the_next_api_version_and_decodes_json(self) -> None:
        calls: list[str] = []

        def fake_call(path, params, app_key, app_secret, iot_token, api_ver="1.0.0"):
            calls.append(api_ver)
            if api_ver == "1.0.2":
                raise AlibabaIoTError(460, {"code": 460})
            return {"code": 200, "data": json.dumps(BULB_TSL)}

        with patch(self.CALL, side_effect=fake_call):
            self.assertEqual(get_thing_tsl_sync("dev", "k", "s", "tok"), BULB_TSL)
        self.assertEqual(calls, ["1.0.2", "1.0.0"])

    def test_auth_error_is_raised_at_once_for_the_token_retry(self) -> None:
        with patch(self.CALL, side_effect=AlibabaIoTError(401, {"code": 401})) as call:
            with self.assertRaises(AlibabaIoTError) as ctx:
                get_thing_tsl_sync("dev", "k", "s", "tok")
        self.assertEqual(ctx.exception.code, 401)
        self.assertEqual(call.call_count, 1)

    def test_raises_the_last_error_when_every_version_fails(self) -> None:
        errors = [AlibabaIoTError(460, {"code": 460}), AlibabaIoTError(29003, {"code": 29003})]
        with patch(self.CALL, side_effect=errors):
            with self.assertRaises(AlibabaIoTError) as ctx:
                get_thing_tsl_sync("dev", "k", "s", "tok")
        self.assertEqual(ctx.exception.code, 29003)


if __name__ == "__main__":
    unittest.main()
