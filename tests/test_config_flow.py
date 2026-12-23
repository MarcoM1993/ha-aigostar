"""Tests for the config flow's verification code step, and the UI strings."""
from __future__ import annotations

import json
import re
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.ha_stubs import install_ha_stubs

install_ha_stubs()

from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.aigostar.alibaba_api import NeedSecurityCodeError  # noqa: E402
from custom_components.aigostar.config_flow import AigostarConfigFlow  # noqa: E402

FLOW = "custom_components.aigostar.config_flow"
COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / "aigostar"
USER_INPUT = {"email": "u@example.com", "password": "pw"}


def _flow() -> AigostarConfigFlow:
    flow = AigostarConfigFlow()
    flow.hass = HomeAssistant()
    return flow


class TestVerificationCode(unittest.IsolatedAsyncioTestCase):
    async def test_code_sent_asks_for_it_and_names_the_address(self) -> None:
        with patch(f"{FLOW}.full_login_sync", side_effect=NeedSecurityCodeError("code")), \
                patch(f"{FLOW}.send_verification_code_sync", return_value={"ok": True}) as send:
            result = await _flow().async_step_user(dict(USER_INPUT))

        send.assert_called_once_with("u@example.com")
        self.assertEqual(result["step_id"], "verify")
        self.assertEqual(result["errors"], {})
        self.assertEqual(result["description_placeholders"], {"email": "u@example.com"})

    async def test_code_not_sent_says_so_instead_of_asking_for_it(self) -> None:
        with patch(f"{FLOW}.full_login_sync", side_effect=NeedSecurityCodeError("code")), \
                patch(f"{FLOW}.send_verification_code_sync", side_effect=ValueError("SmartAPI error")):
            result = await _flow().async_step_user(dict(USER_INPUT))

        self.assertEqual(result["step_id"], "user")
        self.assertEqual(result["errors"], {"base": "code_not_sent"})

    async def test_wrong_code_stays_on_the_code_step(self) -> None:
        flow = _flow()
        flow._email, flow._password = USER_INPUT["email"], USER_INPUT["password"]
        with patch(f"{FLOW}.full_login_sync", side_effect=NeedSecurityCodeError("bad")):
            result = await flow.async_step_verify({"security_code": " 123456 "})

        self.assertEqual(result["step_id"], "verify")
        self.assertEqual(result["errors"], {"base": "invalid_code"})
        self.assertEqual(result["description_placeholders"], {"email": "u@example.com"})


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

    def test_every_translation_has_the_config_errors_and_the_email_placeholder(self) -> None:
        canonical = self._config(COMPONENT / "strings.json")
        files = [COMPONENT / "strings.json", *sorted((COMPONENT / "translations").glob("*.json"))]
        self.assertGreaterEqual(len(files), 4)
        for path in files:
            with self.subTest(file=path.name):
                config = self._config(path)
                self.assertEqual(set(config["error"]), set(canonical["error"]))
                self.assertIn("{email}", config["step"]["verify"]["description"])

    def test_every_translation_has_exactly_the_english_keys_and_placeholders(self) -> None:
        english = _leaves(json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8")))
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
