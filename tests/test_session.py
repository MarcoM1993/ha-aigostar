"""Tests for the session kept in the config entry across restarts."""
from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from tests.fake_cloud import FakeCloud

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import ConfigEntryAuthFailed  # noqa: E402
from homeassistant.helpers.update_coordinator import UpdateFailed  # noqa: E402

from custom_components.aigostar import async_setup_entry  # noqa: E402
from custom_components.aigostar.alibaba_api import (  # noqa: E402
    AigostarAuthError,
    AlibabaIoTError,
    NeedSecurityCodeError,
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
# A token refresh the cloud turns down (checkOrRefreshSession answering 20050)
REFRESH_REFUSED = AlibabaIoTError(20050, {"code": 20050, "message": "request required"})


def _stored(age: float = 600.0, token: str = "stored-token") -> dict:
    """A session as an earlier run kept it, issued age seconds ago."""
    return {
        "iotToken": token,
        "refreshToken": "stored-refresh",
        "identityId": "identity-1",
        "iotTokenExpire": 72000,
        "issuedAt": time.time() - age,
    }


def _entry(session: dict | None = None) -> ConfigEntry:
    data = {CONF_EMAIL: "u@example.com", CONF_PASSWORD: "pw"}
    if session is not None:
        data[CONF_SESSION] = session
    return ConfigEntry(entry_id="e1", data=data)


async def _setup(entry: ConfigEntry) -> tuple[HomeAssistant, AigostarCoordinator]:
    """Set the entry up as a Home Assistant start does."""
    hass = HomeAssistant()
    await async_setup_entry(hass, entry)
    return hass, hass.data[DOMAIN][entry.entry_id]


class TestStoredSession(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.cloud = FakeCloud([dict(dev) for dev in DEVICES], PROPS)
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)

    async def test_without_a_stored_session_setup_logs_in_and_keeps_the_session(self) -> None:
        entry = _entry()
        before = time.time()
        _, coordinator = await _setup(entry)

        self.assertEqual(self.cloud.login_calls, 1)
        self.assertEqual(coordinator._iot_token, "login-token-1")
        stored = entry.data[CONF_SESSION]
        # Only the listed fields are kept (not refreshTokenExpire), with the time
        self.assertLessEqual(set(stored), {*STORED_SESSION_KEYS, "issuedAt"})
        self.assertNotIn("refreshTokenExpire", stored)
        self.assertIn("issuedAt", stored)
        self.assertEqual(stored["iotToken"], "login-token-1")
        self.assertEqual(stored["refreshToken"], "login-refresh-1")
        self.assertEqual(stored["identityId"], "identity-1")
        self.assertEqual(stored["iotTokenExpire"], 72000)
        self.assertGreaterEqual(stored["issuedAt"], before)
        # The credentials stay, for the full login fallback
        self.assertEqual(entry.data[CONF_EMAIL], "u@example.com")
        self.assertEqual(entry.data[CONF_PASSWORD], "pw")

    async def test_restart_reuses_the_stored_session_without_logging_in(self) -> None:
        stored = _stored(age=600)
        self.cloud.valid_tokens = {"stored-token"}
        entry = _entry(stored)
        hass, coordinator = await _setup(entry)

        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(self.cloud.refresh_calls, [])
        self.assertTrue(coordinator.data["bulb"].online)
        self.assertEqual(coordinator._iot_token, "stored-token")
        # The token keeps its age: it is renewed when it really expires
        self.assertEqual(coordinator._token_created, stored["issuedAt"])
        self.assertEqual(hass.config_entries.entry_updates, 0)
        self.assertEqual(entry.data[CONF_SESSION], stored)

    async def test_refused_token_is_refreshed_and_the_new_one_kept(self) -> None:
        self.cloud.valid_tokens = set()  # the stored token no longer works
        entry = _entry(_stored(age=600))
        before = time.time()
        _, coordinator = await _setup(entry)

        self.assertEqual(self.cloud.refresh_calls, [("stored-refresh", "identity-1")])
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "refreshed-token-1")
        self.assertEqual(stored["refreshToken"], "refreshed-refresh-1")
        self.assertGreaterEqual(stored["issuedAt"], before)

        # The next start uses the refreshed token as it is
        _, coordinator = await _setup(entry)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 0)

    async def test_memory_and_storage_agree_after_a_refresh_that_leaves_fields_out(self) -> None:
        # The answer has a new iotToken only: the refresh token and the identity
        # carry over, the lifetime of the old token does not (it gets the default)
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

        # The next start sees the token as the running coordinator did
        _, restarted = await _setup(entry)
        for attr in ("_iot_token", "_refresh_token", "_identity_id", "_token_expire", "_token_created"):
            with self.subTest(attr=attr):
                self.assertEqual(getattr(restarted, attr), getattr(coordinator, attr))
        self.assertEqual(len(self.cloud.refresh_calls), 1)

        # A refresh that reports the lifetime puts it back, in both
        self.cloud.refresh_leaves_out = set()
        await restarted._async_force_refresh_token("refreshed-token-1")
        self.assertEqual(restarted._token_expire, 72000)
        self.assertEqual(entry.data[CONF_SESSION]["iotTokenExpire"], 72000)

    async def test_failed_refresh_falls_back_to_a_full_login_that_is_kept(self) -> None:
        self.cloud.valid_tokens = set()
        self.cloud.refresh_error = REFRESH_REFUSED
        entry = _entry(_stored(age=600))
        _, coordinator = await _setup(entry)

        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertTrue(coordinator.data["bulb"].online)
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "login-token-1")
        # The login's refresh token replaces the old one
        self.assertEqual(stored["refreshToken"], "login-refresh-1")

    async def test_expired_stored_token_is_renewed_before_it_is_used(self) -> None:
        # Past its lifetime by the clock, though the fake cloud would still take it
        self.cloud.valid_tokens = {"stored-token"}
        entry = _entry(_stored(age=72000))
        _, coordinator = await _setup(entry)

        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "refreshed-token-1")

    async def test_refused_login_after_the_stored_session_fails_is_an_auth_failure(self) -> None:
        for login_error in (NeedSecurityCodeError("code needed"), AigostarAuthError("bad password")):
            with self.subTest(error=type(login_error).__name__):
                self.cloud.valid_tokens = set()
                self.cloud.refresh_error = REFRESH_REFUSED
                self.cloud.login_error = login_error
                self.cloud.login_calls = 0
                stored = _stored(age=600)
                entry = _entry(stored)

                with self.assertRaises(ConfigEntryAuthFailed):
                    await _setup(entry)
                # One login per setup attempt, and the stored session is kept
                self.assertEqual(self.cloud.login_calls, 1)
                self.assertEqual(entry.data[CONF_SESSION], stored)

    async def test_unreachable_cloud_during_the_fallback_is_retried_later(self) -> None:
        self.cloud.valid_tokens = set()
        self.cloud.refresh_error = REFRESH_REFUSED
        self.cloud.login_error = ValueError("Network error: timed out")

        # UpdateFailed at the first refresh: Home Assistant retries the setup
        with self.assertRaises(UpdateFailed):
            await _setup(_entry(_stored(age=600)))
        self.assertEqual(self.cloud.login_calls, 1)

    async def test_renewal_while_running_is_kept(self) -> None:
        self.cloud.valid_tokens = {"stored-token"}
        entry = _entry(_stored(age=600))
        _, coordinator = await _setup(entry)

        # Proactive: the token reaches the renewal margin
        coordinator._token_created -= 71000
        await coordinator.async_refresh()
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "refreshed-token-1")

        # Reactive: the cloud drops the token before it expires
        self.cloud.valid_tokens.clear()
        await coordinator.async_refresh()
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "refreshed-token-2")
        self.assertEqual(entry.data[CONF_SESSION]["refreshToken"], "refreshed-refresh-2")
        self.assertEqual(self.cloud.login_calls, 0)

    async def test_unusable_stored_session_means_a_full_login(self) -> None:
        for session in (
            {"iotToken": "", "issuedAt": time.time()},
            {"refreshToken": "stored-refresh", "issuedAt": time.time()},
            {"iotToken": "stored-token"},
            {"iotToken": "stored-token", "issuedAt": "yesterday"},
            "stored-token",
        ):
            with self.subTest(session=session):
                self.cloud.login_calls = 0
                entry = _entry(session)
                _, coordinator = await _setup(entry)
                self.assertEqual(self.cloud.login_calls, 1)
                self.assertEqual(coordinator._iot_token, "login-token-1")
                self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "login-token-1")

    async def test_fields_a_refresh_leaves_out_are_kept(self) -> None:
        # A field added to STORED_SESSION_KEYS later (made up here, so that it
        # is not one of the listed fields) is kept and survives a refresh that
        # does not return it; a full login replaces the whole session.
        self.assertNotIn("laterField", STORED_SESSION_KEYS)
        keys = (*STORED_SESSION_KEYS, "laterField")
        entry = _entry()
        with patch("custom_components.aigostar.coordinator.STORED_SESSION_KEYS", keys):
            coordinator = AigostarCoordinator(
                HomeAssistant(),
                entry,
                email="u@example.com",
                password="pw",
                app_key="k",
                app_secret="s",
                session={
                    "iotToken": "tok",
                    "refreshToken": "r",
                    "identityId": "i",
                    "laterField": "kept",
                },
            )
            self.assertEqual(entry.data[CONF_SESSION]["laterField"], "kept")

            await coordinator._async_force_refresh_token("tok")
            stored = entry.data[CONF_SESSION]
            self.assertEqual(stored["iotToken"], "refreshed-token-1")
            self.assertEqual(stored["laterField"], "kept")

            self.cloud.refresh_error = REFRESH_REFUSED
            await coordinator._async_force_refresh_token("refreshed-token-1")
            self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "login-token-1")
            self.assertNotIn("laterField", entry.data[CONF_SESSION])


class TestConfigFlowSession(unittest.IsolatedAsyncioTestCase):
    async def test_new_entry_keeps_the_session_so_setup_does_not_log_in_again(self) -> None:
        cloud = FakeCloud([dict(dev) for dev in DEVICES], PROPS)
        flow = AigostarConfigFlow()
        flow.hass = HomeAssistant()
        session = cloud._new_session("flow-token", "flow-refresh")
        with (
            patch("custom_components.aigostar.config_flow.full_login_sync", return_value=session),
            patch("custom_components.aigostar.config_flow.list_devices_sync", return_value=DEVICES),
        ):
            result = await flow.async_step_user({CONF_EMAIL: "u@example.com", CONF_PASSWORD: "pw"})

        self.assertEqual(result["type"], "create_entry")
        stored = result["data"][CONF_SESSION]
        self.assertEqual(stored["iotToken"], "flow-token")
        self.assertEqual(stored["refreshToken"], "flow-refresh")
        self.assertNotIn("refreshTokenExpire", stored)
        self.assertIs(stored[SESSION_FROM_CONFIG_FLOW], True)

        with cloud:
            cloud.valid_tokens = {"flow-token"}
            entry = ConfigEntry(entry_id="e1", data=result["data"])
            _, coordinator = await _setup(entry)
        self.assertEqual(cloud.login_calls, 0)
        self.assertEqual(coordinator._iot_token, "flow-token")
        # Only the setup right after the flow sees the flow's mark
        self.assertNotIn(SESSION_FROM_CONFIG_FLOW, entry.data[CONF_SESSION])
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "flow-token")


if __name__ == "__main__":
    unittest.main()
