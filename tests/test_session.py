"""Tests for session persistence, short-TTL/null expiry handling, and reauth triggers."""
from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from tests.fake_cloud import FakeCloud

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady  # noqa: E402

from custom_components.aigostar import async_setup_entry  # noqa: E402
from custom_components.aigostar.alibaba_api import (  # noqa: E402
    AigostarConnectionError,
    AlibabaIoTError,
)
from custom_components.aigostar.config_flow import AigostarConfigFlow  # noqa: E402
from custom_components.aigostar.const import (  # noqa: E402
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SESSION,
    DOMAIN,
    SESSION_FROM_CONFIG_FLOW,
    STORED_SESSION_KEYS,
)
from custom_components.aigostar.coordinator import AigostarCoordinator  # noqa: E402

DEVICES = [{"iotId": "bulb", "nickName": "Kitchen", "status": 1}]
PROPS = {"bulb": {"LightSwitch": 1, "Brightness": 50, "ColorTemperature": 0}}
REFRESH_REFUSED = AlibabaIoTError(20050, {"code": 20050, "message": "request required"})


def _stored(age: float = 600.0, token: str = "stored-token", **extra) -> dict:
    """A session as an earlier run kept it, issued age seconds ago."""
    return {
        "iotToken": token,
        "refreshToken": "stored-refresh",
        "identityId": "identity-1",
        "iotTokenExpire": 72000,
        "issuedAt": time.time() - age,
        **extra,
    }


def _entry(session: dict | str | None = None) -> ConfigEntry:
    data: dict = {CONF_EMAIL: "u@example.com"}
    if session is not None:
        data[CONF_SESSION] = session
    return ConfigEntry(entry_id="e1", data=data)


async def _setup(entry: ConfigEntry) -> tuple[HomeAssistant, AigostarCoordinator]:
    hass = HomeAssistant()
    hass.config_entries.async_add(entry)
    await async_setup_entry(hass, entry)
    return hass, hass.data[DOMAIN][entry.entry_id]


class TestStoredSession(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.cloud = FakeCloud([dict(dev) for dev in DEVICES], PROPS)
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)

    async def test_without_a_stored_session_setup_triggers_reauth(self) -> None:
        for session in (
            None,
            {"iotToken": "", "issuedAt": time.time()},
            {"refreshToken": "stored-refresh", "issuedAt": time.time()},
            {"iotToken": "stored-token"},
            {"iotToken": "stored-token", "issuedAt": "yesterday"},
            {"iotToken": "stored-token", "issuedAt": time.time(), "apiBaseUrl": "https://evil.example"},
            "stored-token",
        ):
            with self.subTest(session=session):
                with self.assertRaises(ConfigEntryAuthFailed):
                    await _setup(_entry(session))

    async def test_restart_reuses_the_stored_session_without_refreshing(self) -> None:
        stored = _stored(age=600)
        self.cloud.valid_tokens = {"stored-token"}
        entry = _entry(stored)
        hass, coordinator = await _setup(entry)

        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(self.cloud.refresh_calls, [])
        self.assertTrue(coordinator.data["bulb"].online)
        self.assertEqual(coordinator._iot_token, "stored-token")
        self.assertEqual(coordinator._token_created, stored["issuedAt"])
        self.assertEqual(hass.config_entries.entry_updates, 0)
        self.assertEqual(dict(entry.data[CONF_SESSION]), stored)

    async def test_refused_token_is_refreshed_and_the_new_one_kept(self) -> None:
        self.cloud.valid_tokens = set()
        entry = _entry(_stored(age=600))
        before = time.time()
        _, coordinator = await _setup(entry)

        self.assertEqual(self.cloud.refresh_calls, [("stored-refresh", "identity-1")])
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "refreshed-token-1")
        self.assertEqual(stored["refreshToken"], "refreshed-refresh-1")
        self.assertGreaterEqual(stored["issuedAt"], before)

        _, coordinator = await _setup(entry)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")
        self.assertEqual(len(self.cloud.refresh_calls), 1)

    async def test_memory_and_storage_agree_after_a_refresh_that_leaves_fields_out(self) -> None:
        self.cloud.valid_tokens = set()
        self.cloud.refresh_leaves_out = {"iotTokenExpire", "refreshToken", "identityId"}
        entry = _entry(_stored(age=600))
        _, coordinator = await _setup(entry)

        self.assertEqual(coordinator._iot_token, "refreshed-token-1")
        self.assertEqual(coordinator._token_expire, 7200)
        self.assertEqual(coordinator._refresh_token, "stored-refresh")
        self.assertEqual(coordinator._identity_id, "identity-1")
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "refreshed-token-1")
        self.assertEqual(stored["refreshToken"], "stored-refresh")
        self.assertEqual(stored["identityId"], "identity-1")
        self.assertNotIn("iotTokenExpire", stored)

        _, restarted = await _setup(entry)
        for attr in ("_iot_token", "_refresh_token", "_identity_id", "_token_expire", "_token_created"):
            with self.subTest(attr=attr):
                self.assertEqual(getattr(restarted, attr), getattr(coordinator, attr))

        self.cloud.refresh_leaves_out = set()
        await restarted._async_force_refresh_token("refreshed-token-1")
        self.assertEqual(restarted._token_expire, 72000)
        self.assertEqual(entry.data[CONF_SESSION]["iotTokenExpire"], 72000)

    async def test_null_and_short_token_expire_do_not_crash_or_loop_every_poll(self) -> None:
        # Null iotTokenExpire falls back to 7200; short TTL (600s) uses half-TTL margin (300s)
        self.cloud.valid_tokens = {"stored-token"}
        entry = _entry(_stored(age=10, iotTokenExpire=600))
        _, coordinator = await _setup(entry)
        self.assertEqual(coordinator._token_expire, 600)
        self.assertEqual(self.cloud.refresh_calls, [])

        # Subsequent polls at age=10s must NOT refresh every 30s!
        await coordinator.async_refresh()
        self.assertEqual(self.cloud.refresh_calls, [])

        # Null iotTokenExpire in refresh payload is safely parsed as 7200
        coordinator_null = AigostarCoordinator(
            HomeAssistant(),
            _entry(),
            cloud=self.cloud,
            session={"iotToken": "tok", "iotTokenExpire": None},
        )
        self.assertEqual(coordinator_null._token_expire, 7200)

    async def test_expired_refresh_token_raises_auth_failed_and_starts_reauth(self) -> None:
        self.cloud.valid_tokens = set()
        self.cloud.refresh_error = REFRESH_REFUSED
        stored = _stored(age=600)
        entry = _entry(stored)

        with self.assertRaises(ConfigEntryAuthFailed):
            await _setup(entry)
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(dict(entry.data[CONF_SESSION]), stored)

        # And if refreshToken expires while already running, HA starts UI reauth
        self.cloud.valid_tokens = {"stored-token"}
        self.cloud.refresh_error = None
        _, coordinator = await _setup(entry)
        self.cloud.valid_tokens.clear()
        self.cloud.refresh_error = REFRESH_REFUSED
        await coordinator.async_refresh()
        self.assertFalse(coordinator.last_update_success)
        self.assertEqual(entry.reauth_started, 1)

    async def test_unreachable_cloud_at_setup_raises_not_ready_without_wiping_flow_flag(self) -> None:
        self.cloud.valid_tokens = set()
        self.cloud.refresh_error = AigostarConnectionError("Network error: timed out")
        stored = _stored(age=600, **{SESSION_FROM_CONFIG_FLOW: True})
        entry = _entry(stored)

        # Real HA contract: UpdateFailed at first refresh becomes ConfigEntryNotReady
        with self.assertRaises(ConfigEntryNotReady):
            await _setup(entry)
        # SESSION_FROM_CONFIG_FLOW is preserved in storage because first refresh did not succeed
        self.assertTrue(entry.data[CONF_SESSION].get(SESSION_FROM_CONFIG_FLOW))

    async def test_renewal_while_running_is_kept(self) -> None:
        self.cloud.valid_tokens = {"stored-token"}
        entry = _entry(_stored(age=600))
        _, coordinator = await _setup(entry)

        coordinator._token_created -= 71000
        await coordinator.async_refresh()
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "refreshed-token-1")

        self.cloud.valid_tokens.clear()
        await coordinator.async_refresh()
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "refreshed-token-2")
        self.assertEqual(entry.data[CONF_SESSION]["refreshToken"], "refreshed-refresh-2")

    async def test_fields_a_refresh_leaves_out_are_kept(self) -> None:
        self.assertNotIn("laterField", STORED_SESSION_KEYS)
        keys = (*STORED_SESSION_KEYS, "laterField")
        hass = HomeAssistant()
        entry = _entry()
        hass.config_entries.async_add(entry)
        with patch("custom_components.aigostar.coordinator.STORED_SESSION_KEYS", keys):
            coordinator = AigostarCoordinator(
                hass,
                entry,
                cloud=self.cloud,
                session={
                    "iotToken": "tok",
                    "refreshToken": "r",
                    "identityId": "i",
                    "laterField": "kept",
                },
            )
            await coordinator.async_config_entry_first_refresh()
            self.assertEqual(entry.data[CONF_SESSION]["laterField"], "kept")

            await coordinator._async_force_refresh_token("tok")
            stored = entry.data[CONF_SESSION]
            self.assertEqual(stored["iotToken"], "refreshed-token-1")
            self.assertEqual(stored["laterField"], "kept")


class TestConfigFlowSession(unittest.IsolatedAsyncioTestCase):
    async def test_new_entry_keeps_session_without_password_and_setup_reuses_it(self) -> None:
        cloud = FakeCloud([dict(dev) for dev in DEVICES], PROPS)
        with cloud:
            flow = AigostarConfigFlow()
            flow.hass = HomeAssistant()
            result = await flow.async_step_user({CONF_EMAIL: "u@example.com", CONF_PASSWORD: "pw"})

            self.assertEqual(result["type"], "create_entry")
            self.assertNotIn(CONF_PASSWORD, result["data"])
            stored = result["data"][CONF_SESSION]
            self.assertEqual(stored["iotToken"], "login-token-1")
            self.assertEqual(stored["refreshToken"], "login-refresh-1")
            self.assertNotIn("refreshTokenExpire", stored)
            self.assertIs(stored[SESSION_FROM_CONFIG_FLOW], True)
            self.assertEqual(cloud.login_calls, 1)

            cloud.valid_tokens = {"login-token-1"}
            entry = ConfigEntry(entry_id="e1", data=result["data"])
            _, coordinator = await _setup(entry)
            self.assertEqual(cloud.login_calls, 1)
            self.assertEqual(coordinator._iot_token, "login-token-1")
            self.assertNotIn(SESSION_FROM_CONFIG_FLOW, entry.data[CONF_SESSION])


if __name__ == "__main__":
    unittest.main()
