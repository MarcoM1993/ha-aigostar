"""Tests for the diagnostics download and the TSL API call."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from tests.fake_cloud import FakeCloud, async_setup_coordinator

from custom_components.aigostar.alibaba_api import (  # noqa: E402
    AigostarCloud,
    AlibabaIoTError,
    TslUnavailableError,
)
from custom_components.aigostar.diagnostics import (  # noqa: E402
    REDACTED,
    async_get_config_entry_diagnostics,
)

BULB_TSL = {
    "profile": {"productKey": "pk_bulb", "deviceName": "dn_bulb_a"},
    "link": "/sys/pk_bulb/dn_bulb_a/thing/",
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
                "bulb_a": {
                    "LightSwitch": 1,
                    "WIFI_AP_BSSID": "aa:bb:cc:dd:ee:ff",
                    "WiFI_RSSI": -60,
                    "MachineStatus": 2,
                    "LocationMode": 1,
                    "TokenCount": 3,
                },
                "bulb_b": {"LightSwitch": 0},
                "strip": {"powerstate": 1, "Brightness": 40},
            },
        )
        self.cloud.tsl = {"pk_bulb": BULB_TSL}
        self.cloud.tsl_errors = {
            "pk_strip": TslUnavailableError({
                "1.0.2": AlibabaIoTError(
                    460, {"code": 460, "message": "request parameter error", "localizedMsg": "bad"}
                ),
                "1.0.0": AlibabaIoTError(29003, {"code": 29003, "message": "no permission"}),
            }),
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
        self.assertEqual(bulb["tsl_api_ver"], "1.0.2")
        # The TSL only describes the properties: their identifiers stay readable,
        # while the device it was read through is removed from it
        self.assertEqual(bulb["tsl"]["properties"], BULB_TSL["properties"])
        self.assertEqual(bulb["tsl"]["profile"], {"productKey": "pk_bulb", "deviceName": REDACTED})
        self.assertEqual(bulb["tsl"]["link"], f"/sys/pk_bulb/{REDACTED}/thing/")
        # Both apiVer answers are kept when neither works
        strip = diag["products"]["pk_strip"]
        self.assertNotIn("tsl", strip)
        self.assertNotIn("tsl_api_ver", strip)
        self.assertEqual(
            strip["tsl_error"],
            {
                "1.0.2": {"code": 460, "message": "request parameter error", "localized_message": "bad"},
                "1.0.0": {"code": 29003, "message": "no permission", "localized_message": None},
            },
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
            "bulb_a", "dn_bulb_a", "dn_bulb_b", "dn_strip", "dn_denied",
            "Kitchen", "owner@example.com", "aa:bb:cc:dd:ee:ff",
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
        # Property identifiers are matched whole: words that merely contain
        # "mac", "location" or "token" keep their values
        for key, value in (
            ("WiFI_RSSI", -60), ("MachineStatus", 2), ("LocationMode", 1), ("TokenCount", 3),
        ):
            self.assertEqual(with_bssid["cloud_properties"][key], value)
            self.assertEqual(with_bssid["polled_properties"][key], value)

    async def test_account_email_is_scrubbed_wherever_it_appears(self) -> None:
        self.entry.data = {"email": "u@example.com"}
        self.cloud.tsl["pk_bulb"] = dict(BULB_TSL, desc="owned by u@example.com")
        diag = await async_get_config_entry_diagnostics(self.hass, self.entry)
        dumped = json.dumps(diag)
        self.assertNotIn("u@example.com", dumped)
        self.assertNotIn('"pw"', dumped)
        self.assertEqual(diag["products"]["pk_bulb"]["tsl"]["desc"], f"owned by {REDACTED}")

    async def test_stored_session_secrets_are_scrubbed_wherever_they_appear(self) -> None:
        self.entry.data = {
            "email": "u@example.com",
            "session": {
                "iotToken": "secret-iot-token",
                "refreshToken": "secret-refresh-token",
                "identityId": "secret-identity",
                "iotTokenExpire": 72000,
                "issuedAt": 1766500000.0,
            },
        }
        self.cloud.tsl["pk_bulb"] = dict(BULB_TSL, desc="token secret-iot-token")
        self.cloud.get_errors["bulb_b"] = ValueError("refused: secret-refresh-token")
        diag = await async_get_config_entry_diagnostics(self.hass, self.entry)
        dumped = json.dumps(diag)

        for secret in ("secret-iot-token", "secret-refresh-token", "secret-identity"):
            self.assertNotIn(secret, dumped)
        self.assertEqual(diag["products"]["pk_bulb"]["tsl"]["desc"], f"token {REDACTED}")
        bulb_b = next(d for d in diag["devices"] if "cloud_properties_error" in d
                      and d["cloud_properties_error"].get("error") == "ValueError")
        self.assertEqual(bulb_b["cloud_properties_error"]["message"], f"refused: {REDACTED}")


    async def test_short_devicename_in_tsl_and_case_insensitive_email_are_redacted(self) -> None:
        # Even a <6-char deviceName in TSL profile/link and mixed-case email are scrubbed
        self.entry.data = {"email": "  Owner@Example.COM "}
        self.cloud.tsl["pk_bulb"] = {
            "profile": {"productKey": "pk_bulb", "deviceName": "short"},
            "link": "/sys/pk_bulb/short/thing/",
            "desc": "Contact owner@example.com or Kitchen",
            "properties": BULB_TSL["properties"],
        }
        diag = await async_get_config_entry_diagnostics(self.hass, self.entry)
        dumped = json.dumps(diag)
        self.assertEqual(
            diag["products"]["pk_bulb"]["tsl"]["profile"],
            {"productKey": "pk_bulb", "deviceName": REDACTED},
        )
        self.assertEqual(
            diag["products"]["pk_bulb"]["tsl"]["link"],
            f"/sys/pk_bulb/{REDACTED}/thing/",
        )
        self.assertNotIn("owner@example.com", dumped.lower())
        self.assertNotIn("Kitchen", dumped)
        self.assertIn("session_health", diag)


class TestThingTslApi(unittest.IsolatedAsyncioTestCase):
    async def test_falls_back_to_the_next_api_version_and_decodes_json(self) -> None:
        calls: list[str] = []
        cloud = AigostarCloud(None)  # type: ignore[arg-type]

        async def fake_call(
            path, params, iot_token, *, api_ver="1.0.0", base_url=None,
        ):
            calls.append(api_ver)
            if api_ver == "1.0.2":
                raise AlibabaIoTError(460, {"code": 460})
            return {"code": 200, "data": json.dumps(BULB_TSL)}

        with patch.object(cloud, "_call", side_effect=fake_call):
            self.assertEqual(await cloud.get_tsl("dev", "tok"), ("1.0.0", BULB_TSL))
        self.assertEqual(calls, ["1.0.2", "1.0.0"])

    async def test_first_version_that_answers_is_reported(self) -> None:
        cloud = AigostarCloud(None)  # type: ignore[arg-type]
        with patch.object(cloud, "_call", return_value={"code": 200, "data": BULB_TSL}) as call:
            self.assertEqual(await cloud.get_tsl("dev", "tok"), ("1.0.2", BULB_TSL))
        self.assertEqual(call.call_count, 1)

    async def test_auth_error_is_raised_at_once_for_the_token_retry(self) -> None:
        cloud = AigostarCloud(None)  # type: ignore[arg-type]
        with patch.object(cloud, "_call", side_effect=AlibabaIoTError(401, {"code": 401})) as call:
            with self.assertRaises(AlibabaIoTError) as ctx:
                await cloud.get_tsl("dev", "tok")
        self.assertEqual(ctx.exception.code, 401)
        self.assertEqual(call.call_count, 1)

    async def test_keeps_every_version_error_when_all_fail(self) -> None:
        cloud = AigostarCloud(None)  # type: ignore[arg-type]
        errors = [AlibabaIoTError(460, {"code": 460}), AlibabaIoTError(29003, {"code": 29003})]
        with patch.object(cloud, "_call", side_effect=errors):
            with self.assertRaises(TslUnavailableError) as ctx:
                await cloud.get_tsl("dev", "tok")
        self.assertEqual(
            {api_ver: err.code for api_ver, err in ctx.exception.errors.items()},
            {"1.0.2": 460, "1.0.0": 29003},
        )


if __name__ == "__main__":
    unittest.main()
