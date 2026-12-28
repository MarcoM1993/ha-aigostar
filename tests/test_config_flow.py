"""Tests for the config flow: multi-account setup, 2FA verification, UI reauth, and translations."""
from __future__ import annotations

import json
from pathlib import Path
import re
import unittest

from tests.fake_cloud import FakeCloud
from tests.ha_stubs import install_ha_stubs

install_ha_stubs()

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.aigostar.alibaba_api import (  # noqa: E402
    LEGACY_DEVICE_ID,
    AigostarAuthError,
    AigostarConnectionError,
    AigostarError,
    NeedSecurityCodeError,
)
from custom_components.aigostar.config_flow import AigostarConfigFlow  # noqa: E402
from custom_components.aigostar.const import (  # noqa: E402
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SESSION,
)

COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / "aigostar"
USER_INPUT = {"email": "u@example.com", "password": "pw"}


def _flow(hass: HomeAssistant | None = None) -> AigostarConfigFlow:
    flow = AigostarConfigFlow()
    flow.hass = hass or HomeAssistant()
    return flow


class TestConfigFlowAndReauth(unittest.IsolatedAsyncioTestCase):
    async def test_setup_stores_no_password_and_assigns_unique_device_id(self) -> None:
        cloud = FakeCloud([{"iotId": "bulb1", "status": 1}], {})
        cloud.login_identity_id = "ident-abc"
        with cloud:
            flow = _flow()
            result = await flow.async_step_user({"email": "  U@Example.com ", "password": "secret"})

        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "Aigostar (U@Example.com)")
        self.assertEqual(flow.unique_id, "ident-abc")
        self.assertNotIn(CONF_PASSWORD, result["data"])
        self.assertEqual(result["data"][CONF_EMAIL], "U@Example.com")
        self.assertTrue(result["data"][CONF_DEVICE_ID])
        self.assertNotEqual(result["data"][CONF_DEVICE_ID], LEGACY_DEVICE_ID)
        self.assertIn(CONF_SESSION, result["data"])
        self.assertFalse(cloud.closed)

    async def test_multi_account_allows_distinct_accounts_and_aborts_duplicate_before_login(self) -> None:
        hass = HomeAssistant()
        existing = ConfigEntry(
            entry_id="e1",
            unique_id="ident-1",
            data={CONF_EMAIL: "first@example.com"},
        )
        hass.config_entries.async_add(existing)

        cloud = FakeCloud([{"iotId": "bulb2", "status": 1}], {})
        cloud.login_identity_id = "ident-2"
        with cloud:
            # Duplicate email (case/whitespace variation) aborts BEFORE calling cloud.login
            dup_result = await _flow(hass).async_step_user(
                {"email": " FIRST@example.com ", "password": "pw"}
            )
            self.assertEqual(dup_result, {"type": "abort", "reason": "already_configured"})
            self.assertEqual(cloud.login_calls, 0)

            # A second distinct account succeeds
            second_flow = _flow(hass)
            ok_result = await second_flow.async_step_user(
                {"email": "second@example.com", "password": "pw2"}
            )
            self.assertEqual(ok_result["type"], "create_entry")
            self.assertEqual(second_flow.unique_id, "ident-2")
            self.assertEqual(cloud.login_calls, 1)

    async def test_code_sent_asks_for_it_and_completes_entry(self) -> None:
        cloud = FakeCloud([{"iotId": "b1", "status": 1}], {})
        cloud.login_error = NeedSecurityCodeError("code")
        with cloud:
            flow = _flow()
            result = await flow.async_step_user(dict(USER_INPUT))
            self.assertEqual(cloud.send_code_calls, ["u@example.com"])
            self.assertEqual(result["step_id"], "verify")
            self.assertEqual(result["errors"], {})
            self.assertEqual(result["description_placeholders"], {"email": "u@example.com"})

            cloud.login_error = None
            done = await flow.async_step_verify({"security_code": " 654321 "})
            self.assertEqual(done["type"], "create_entry")
            self.assertEqual(cloud.login_args[-1], ("u@example.com", "pw", "654321"))
            self.assertNotIn(CONF_PASSWORD, done["data"])

    async def test_code_not_sent_says_so_instead_of_asking_for_it(self) -> None:
        cloud = FakeCloud([], {})
        cloud.login_error = NeedSecurityCodeError("code")
        cloud.send_code_error = AigostarError("SmartAPI error")
        with cloud:
            result = await _flow().async_step_user(dict(USER_INPUT))

        self.assertEqual(result["step_id"], "user")
        self.assertEqual(result["errors"], {"base": "code_not_sent"})

    async def test_wrong_code_and_auth_vs_network_error_keys(self) -> None:
        cloud = FakeCloud([], {})
        with cloud:
            flow = _flow()
            cloud.login_error = AigostarAuthError("bad credentials")
            res_auth = await flow.async_step_user(dict(USER_INPUT))
            self.assertEqual(res_auth["errors"], {"base": "invalid_auth"})

            cloud.login_error = AigostarConnectionError("timeout")
            res_conn = await flow.async_step_user(dict(USER_INPUT))
            self.assertEqual(res_conn["errors"], {"base": "cannot_connect"})

            # Both NeedSecurityCodeError and AigostarAuthError on verify map to invalid_code
            for err in (NeedSecurityCodeError("bad"), AigostarAuthError("expired code")):
                cloud.login_error = err
                res_verify = await flow.async_step_verify({"security_code": " 123456 "})
                self.assertEqual(res_verify["step_id"], "verify")
                self.assertEqual(res_verify["errors"], {"base": "invalid_code"})

    async def test_reauth_flow_with_2fa_updates_and_reloads_existing_entry(self) -> None:
        hass = HomeAssistant()
        entry = ConfigEntry(
            entry_id="e_reauth",
            unique_id="identity-1",
            data={
                CONF_EMAIL: "u@example.com",
                CONF_DEVICE_ID: LEGACY_DEVICE_ID,
                CONF_SESSION: {"iotToken": "old", "issuedAt": 1.0},
            },
        )
        hass.config_entries.async_add(entry)

        cloud = FakeCloud([{"iotId": "bulb", "status": 1}], {})
        cloud.login_error = NeedSecurityCodeError("2fa required")
        with cloud:
            flow = _flow(hass)
            flow.context = {"entry_id": entry.entry_id}
            step1 = await flow.async_step_reauth(entry.data)
            self.assertEqual(step1["step_id"], "reauth_confirm")
            self.assertEqual(step1["description_placeholders"], {"email": "u@example.com"})

            step2 = await flow.async_step_reauth_confirm({CONF_PASSWORD: "new_pw"})
            self.assertEqual(step2["step_id"], "verify")
            self.assertEqual(cloud.send_code_calls, ["u@example.com"])
            # Preserved the entry's existing trusted cuid
            self.assertEqual(cloud.device_id, LEGACY_DEVICE_ID)

            cloud.login_error = None
            finish = await flow.async_step_verify({"security_code": "999888"})
            self.assertEqual(finish, {"type": "abort", "reason": "reauth_successful"})

        self.assertEqual(hass.config_entries.reloads, ["e_reauth"])
        self.assertNotIn(CONF_PASSWORD, entry.data)
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "login-token-2")

    async def test_reauth_aborts_on_mismatched_identity(self) -> None:
        hass = HomeAssistant()
        entry = ConfigEntry(
            entry_id="e_reauth",
            unique_id="identity-original",
            data={CONF_EMAIL: "u@example.com"},
        )
        hass.config_entries.async_add(entry)

        cloud = FakeCloud([], {})
        cloud.login_identity_id = "identity-someone-else"
        with cloud:
            flow = _flow(hass)
            flow.context = {"entry_id": entry.entry_id}
            await flow.async_step_reauth(entry.data)
            res = await flow.async_step_reauth_confirm({CONF_PASSWORD: "pw"})
            self.assertEqual(res, {"type": "abort", "reason": "reauth_account_mismatch"})


PLACEHOLDER = re.compile(r"\{\w+\}")


def _leaves(node: dict, prefix: str = "") -> dict[str, str]:
    """Flatten a translation file into {"config.step.user.title": "...", ...}."""
    leaves: dict[str, str] = {}
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            leaves.update(_leaves(value, f"{path}."))
        else:
            leaves[path] = value
    return leaves


class TestStrings(unittest.TestCase):
    def _config(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))["config"]

    def test_strings_json_matches_english_translation_identically(self) -> None:
        strings_data = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
        en_data = json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(strings_data, en_data)

    def test_every_translation_has_the_config_errors_and_the_email_placeholder(self) -> None:
        canonical = self._config(COMPONENT / "strings.json")
        files = [COMPONENT / "strings.json", *sorted((COMPONENT / "translations").glob("*.json"))]
        self.assertGreaterEqual(len(files), 6)
        for path in files:
            with self.subTest(file=path.name):
                config = self._config(path)
                self.assertEqual(set(config["error"]), set(canonical["error"]))
                self.assertIn("{email}", config["step"]["verify"]["description"])
                self.assertIn("{email}", config["step"]["reauth_confirm"]["description"])

    def test_every_translation_has_exactly_the_english_keys_and_placeholders(self) -> None:
        english = _leaves(
            json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))
        )
        files = [COMPONENT / "strings.json", *sorted((COMPONENT / "translations").glob("*.json"))]
        for path in files:
            with self.subTest(file=path.name):
                leaves = _leaves(json.loads(path.read_text(encoding="utf-8")))
                self.assertEqual(set(leaves), set(english))
                for key, text in english.items():
                    self.assertEqual(
                        set(PLACEHOLDER.findall(leaves[key])), set(PLACEHOLDER.findall(text)), key
                    )


if __name__ == "__main__":
    unittest.main()
