"""Tests for renewing iotToken with /account/checkOrRefreshSession, Issue #27, and reauth."""
from __future__ import annotations

import asyncio
import json
import unittest

from tests.fake_cloud import FakeCloud, async_setup_coordinator

from homeassistant.exceptions import ConfigEntryAuthFailed  # noqa: E402

from custom_components.aigostar.alibaba_api import (  # noqa: E402
    PATH_REFRESH,
    AigostarCloud,
    AlibabaIoTError,
)
from custom_components.aigostar.coordinator import TOKEN_REFRESH_MARGIN_SECONDS  # noqa: E402

LIGHT = {"iotId": "bulb1", "nickName": "Lamp", "status": 1}
LIGHT_PROPS = {"bulb1": {"LightSwitch": 1, "Brightness": 50, "ColorTemperature": 0}}


class _FakeAioResponse:
    def __init__(self, status: int, payload: dict, headers: dict | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self._raw = json.dumps(payload).encode("utf-8")

    async def __aenter__(self) -> _FakeAioResponse:
        return self

    async def __aexit__(self, *exc_info) -> None:
        return None

    async def read(self) -> bytes:
        return self._raw


class FakeSessionGateway:
    """The IoT gateway's checkOrRefreshSession, faked at the aiohttp layer."""

    def __init__(self, app_key: str = "k", refresh_token: str = "r", identity_id: str = "i"):
        self.app_key = app_key
        self.refresh_token = refresh_token
        self.identity_id = identity_id
        self.current_token: str | None = "tok"
        self.requests: list[tuple[str, dict]] = []
        self._issued = 0

    def request(self, method, url, *, data=None, headers=None, timeout=None, allow_redirects=True):
        path = url.path
        body = json.loads(data.decode("utf-8"))
        self.requests.append((path, body))
        if path != PATH_REFRESH:
            raise AssertionError(f"unexpected call to {path}")
        return _FakeAioResponse(200, self._refresh(body))

    async def close(self) -> None:
        pass

    def _refresh(self, body: dict) -> dict:
        request = (body.get("params") or {}).get("request")
        if not isinstance(request, dict) or request.get("appKey") != self.app_key:
            return {"code": 20050, "message": "fake gateway: params not in a request object"}
        if (
            request.get("refreshToken") != self.refresh_token
            or request.get("identityId") != self.identity_id
        ):
            return {"code": 400, "message": "fake gateway: unknown refreshToken"}
        self._issued += 1
        self.current_token = f"tok{self._issued}"
        self.refresh_token = f"r{self._issued}"
        return {
            "code": 200,
            "data": {
                "iotToken": self.current_token,
                "iotTokenExpire": 7200,
                "refreshToken": self.refresh_token,
                "refreshTokenExpire": 720000,
                "identityId": self.identity_id,
            },
        }


class TokenCheckingCloud(FakeCloud):
    """A FakeCloud whose device list answers 401 to any iotToken except gateway.current_token."""

    def __init__(self, gateway: FakeSessionGateway, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.gateway = gateway
        self.real_api = AigostarCloud(gateway, app_key="k", app_secret="s")  # type: ignore[arg-type]
        self.list_tokens: list[str] = []

    async def list_devices(self, iot_token: str, *, base_url: str | None = None):
        self.list_tokens.append(iot_token)
        if iot_token != self.gateway.current_token:
            raise AlibabaIoTError(401, {"code": 401, "message": "request auth error."})
        return await super().list_devices(iot_token, base_url=base_url)

    async def refresh_session(
        self, refresh_token: str, identity_id: str, *, base_url: str | None = None
    ):
        self.base_urls.append(base_url)
        return await self.real_api.refresh_session(
            refresh_token, identity_id, base_url=base_url
        )


class TestRefreshRequest(unittest.IsolatedAsyncioTestCase):
    """The checkOrRefreshSession call as it goes on the wire."""

    async def test_refresh_params_are_wrapped_with_app_key(self) -> None:
        gateway = FakeSessionGateway()
        api = AigostarCloud(gateway, app_key="k", app_secret="s")  # type: ignore[arg-type]
        session = await api.refresh_session("r", "i")

        self.assertEqual(len(gateway.requests), 1)
        path, body = gateway.requests[0]
        self.assertEqual(path, PATH_REFRESH)
        self.assertEqual(
            body["params"],
            {"request": {"refreshToken": "r", "identityId": "i", "appKey": "k"}},
        )
        self.assertEqual(body["request"]["apiVer"], "1.0.4")
        self.assertEqual(body["request"]["appKey"], "k")
        self.assertNotIn("iotToken", body["request"])
        self.assertEqual(session["iotToken"], "tok1")
        self.assertEqual(session["refreshToken"], "r1")


class TestCoordinatorRenewsViaRefresh(unittest.IsolatedAsyncioTestCase):
    """The coordinator renews its iotToken via refreshToken."""

    async def test_proactive_renewal_uses_refresh_token(self) -> None:
        gateway = FakeSessionGateway()
        cloud = TokenCheckingCloud(gateway, [dict(LIGHT)], LIGHT_PROPS)
        with cloud:
            _, _, coordinator = await async_setup_coordinator()
            self.assertEqual(gateway.requests, [])

            for expected_token, expected_refresh in (("tok1", "r1"), ("tok2", "r2")):
                coordinator._token_created -= (
                    coordinator._token_expire - TOKEN_REFRESH_MARGIN_SECONDS + 1
                )
                await coordinator.async_refresh()
                self.assertEqual(coordinator._iot_token, expected_token)
                self.assertEqual(coordinator._refresh_token, expected_refresh)
                self.assertEqual(cloud.list_tokens[-1], expected_token)

            self.assertEqual(
                [body["params"]["request"]["refreshToken"] for _, body in gateway.requests],
                ["r", "r1"],
            )
            self.assertTrue(coordinator.last_update_success)
            self.assertTrue(coordinator.data["bulb1"].online)

    async def test_auth_error_renews_via_refresh_token(self) -> None:
        gateway = FakeSessionGateway()
        cloud = TokenCheckingCloud(gateway, [dict(LIGHT)], LIGHT_PROPS)
        with cloud:
            _, _, coordinator = await async_setup_coordinator()

            gateway.current_token = None
            await coordinator.async_refresh()

            self.assertEqual(len(gateway.requests), 1)
            self.assertEqual(coordinator._iot_token, "tok1")
            self.assertEqual(cloud.list_tokens, ["tok", "tok", "tok1"])
            self.assertTrue(cloud.base_urls)
            self.assertEqual(set(cloud.base_urls), {None})
            self.assertTrue(coordinator.last_update_success)
            self.assertTrue(coordinator.data["bulb1"].online)


class TestRefreshedTokenRefusedAndIssue27(unittest.IsolatedAsyncioTestCase):
    """checkOrRefreshSession answers, or per-device 401 occurs (Refs #27)."""

    def setUp(self) -> None:
        self.cloud = FakeCloud([dict(LIGHT)], LIGHT_PROPS)
        self.cloud.valid_tokens = {"tok"}
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)

    def _drop_the_session(self) -> None:
        self.cloud.valid_tokens.clear()
        self.cloud.refreshed_tokens_work = False

    async def test_refused_at_two_polls_in_a_row_starts_ui_reauth(self) -> None:
        _, entry, coordinator = await async_setup_coordinator()
        self._drop_the_session()

        # First poll: refreshed token refused -> fails poll without demanding reauth yet
        await coordinator.async_refresh()
        self.assertFalse(coordinator.last_update_success)
        self.assertEqual(self.cloud.refresh_calls, [("r", "i")])
        self.assertEqual(entry.reauth_started, 0)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")

        # Second consecutive poll: refused again -> escalates to ConfigEntryAuthFailed / UI reauth
        await coordinator.async_refresh()
        self.assertFalse(coordinator.last_update_success)
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(entry.reauth_started, 1)

    async def test_a_passing_refusal_of_a_refreshed_token_triggers_no_reauth(self) -> None:
        _, entry, coordinator = await async_setup_coordinator()
        self._drop_the_session()

        await coordinator.async_refresh()
        self.assertFalse(coordinator.last_update_success)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")
        self.assertEqual(entry.reauth_started, 0)

        # Next poll accepts the refreshed token: recovers cleanly without reauth
        self.cloud.valid_tokens.add("refreshed-token-1")
        await coordinator.async_refresh()
        self.assertTrue(coordinator.last_update_success)
        self.assertEqual(entry.reauth_started, 0)
        self.assertFalse(coordinator._refreshed_token_refused)

        # Later normal expiry refreshes again cleanly
        self.cloud.valid_tokens.discard("refreshed-token-1")
        self.cloud.refreshed_tokens_work = True
        await coordinator.async_refresh()
        self.assertTrue(coordinator.last_update_success)
        self.assertEqual(len(self.cloud.refresh_calls), 2)
        self.assertEqual(entry.reauth_started, 0)

    async def test_at_setup_a_refused_refreshed_token_raises_auth_failed_at_once(self) -> None:
        self._drop_the_session()
        with self.assertRaises(ConfigEntryAuthFailed):
            await async_setup_coordinator()
        self.assertEqual(len(self.cloud.refresh_calls), 1)

    async def test_concurrent_calls_share_one_refresh(self) -> None:
        self.cloud.yield_on_io = True
        _, _, coordinator = await async_setup_coordinator()
        self.cloud.valid_tokens.clear()
        self.cloud.refreshed_tokens_work = True

        results = await asyncio.gather(
            *(
                coordinator._async_call_with_auth_retry(
                    self.cloud.list_devices,
                    escalate_if_refresh_refused=True,
                )
                for _ in range(3)
            )
        )
        self.assertEqual([len(devices) for devices in results], [1, 1, 1])
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")

    async def test_per_device_401_during_poll_causes_zero_token_refresh_storm(self) -> None:
        # Issue #27 + AIG-05: list_devices accepts the token, per-device get_properties
        # answers 401. Must NOT rotate tokens or write config storage every 30s!
        hass, entry, coordinator = await async_setup_coordinator()
        self.cloud.valid_tokens = None
        self.cloud.get_errors["bulb1"] = AlibabaIoTError(
            401, {"code": 401, "message": "request auth error."}
        )
        updates_after_setup = hass.config_entries.entry_updates

        for _ in range(5):
            await coordinator.async_refresh()
            self.assertFalse(coordinator.data["bulb1"].online)

        # Zero token refreshes and zero extra disk writes across 5 polls!
        self.assertEqual(self.cloud.refresh_calls, [])
        self.assertEqual(hass.config_entries.entry_updates, updates_after_setup)
        self.assertEqual(entry.reauth_started, 0)
        self.assertTrue(coordinator.last_update_success)

        # A standalone command outside poll tries one refresh, never starts reauth unless refresh fails
        self.cloud.set_errors["bulb1"] = self.cloud.get_errors["bulb1"]
        self.assertFalse(
            await coordinator.async_set_device_properties("bulb1", {"LightSwitch": 0})
        )
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(entry.reauth_started, 0)


if __name__ == "__main__":
    unittest.main()
