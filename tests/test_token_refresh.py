"""Tests for renewing the iotToken with /account/checkOrRefreshSession."""
from __future__ import annotations

import asyncio
import io
import json
import unittest
import urllib.parse
from unittest.mock import patch

from tests.fake_cloud import COORDINATOR, FakeCloud, async_setup_coordinator

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import ConfigEntryAuthFailed  # noqa: E402
from homeassistant.helpers.update_coordinator import UpdateFailed  # noqa: E402

from custom_components.aigostar import alibaba_api  # noqa: E402
from custom_components.aigostar import coordinator as coordinator_module  # noqa: E402
from custom_components.aigostar.alibaba_api import (  # noqa: E402
    PATH_REFRESH,
    AlibabaIoTError,
    NeedSecurityCodeError,
    refresh_iot_token_sync,
)
from custom_components.aigostar.coordinator import (  # noqa: E402
    TOKEN_REFRESH_FAILURE_COOLDOWN_SECONDS,
    TOKEN_REFRESH_MARGIN_SECONDS,
)

LIGHT = {"iotId": "bulb1", "nickName": "Lamp", "status": 1}
LIGHT_PROPS = {"bulb1": {"LightSwitch": 1, "Brightness": 50, "ColorTemperature": 0}}


class FakeSessionGateway:
    """The IoT gateway's checkOrRefreshSession, faked at the HTTP layer.

    As the forks found on the real gateway, it accepts the call only when its
    params are wrapped in a "request" object that carries the appKey; sent any
    other way, it answers code 20050. Each refresh issues a new iotToken and
    rotates the refreshToken; current_token is the iotToken the cloud accepts.
    """

    def __init__(self, app_key: str = "k", refresh_token: str = "r", identity_id: str = "i"):
        self.app_key = app_key
        self.refresh_token = refresh_token
        self.identity_id = identity_id
        self.current_token: str | None = "tok"
        self.requests: list[tuple[str, dict]] = []
        self._issued = 0

    def urlopen(self, req, timeout=None):
        path = urllib.parse.urlsplit(req.full_url).path
        body = json.loads(req.data)
        self.requests.append((path, body))
        if path != PATH_REFRESH:
            raise AssertionError(f"unexpected call to {path}")
        return io.BytesIO(json.dumps(self._refresh(body)).encode("utf-8"))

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

    def patch(self):
        return patch.object(alibaba_api.urllib.request, "urlopen", side_effect=self.urlopen)


class TokenCheckingCloud(FakeCloud):
    """A FakeCloud whose device list answers 401 to any iotToken but the current one.

    Both calls take the base_url the coordinator adds when the session names
    the account's IoT gateway; None means the API client's default gateway.
    """

    def __init__(self, gateway: FakeSessionGateway, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.gateway = gateway
        self.list_tokens: list[str] = []

    def _list_devices(self, app_key, app_secret, iot_token, base_url=None):
        self.list_tokens.append(iot_token)
        if iot_token != self.gateway.current_token:
            raise AlibabaIoTError(401, {"code": 401, "message": "request auth error."})
        # FakeCloud records the gateway of each call in base_urls
        return super()._list_devices(app_key, app_secret, iot_token, base_url)

    def _refresh(self, refresh_token, identity_id, app_key, app_secret, base_url=None):
        # Where FakeCloud fakes the token refresh itself, keep the real one:
        # these tests check what it sends on the wire, through FakeSessionGateway.
        # The gateway goes through only when there is one, so the call also
        # fits a refresh_iot_token_sync that takes no base_url.
        gateway = {} if base_url is None else {"base_url": base_url}
        return alibaba_api.refresh_iot_token_sync(
            refresh_token, identity_id, app_key, app_secret, **gateway
        )


class TestRefreshRequest(unittest.TestCase):
    """The checkOrRefreshSession call as it goes on the wire."""

    def test_refresh_params_are_wrapped_with_app_key(self) -> None:
        gateway = FakeSessionGateway()
        with gateway.patch():
            session = refresh_iot_token_sync("r", "i", "k", "s")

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
    """The coordinator renews its iotToken with the refreshToken, never a full login."""

    async def test_proactive_renewal_uses_refresh_token_without_login(self) -> None:
        gateway = FakeSessionGateway()
        cloud = TokenCheckingCloud(gateway, [dict(LIGHT)], LIGHT_PROPS)
        with (
            cloud,
            gateway.patch(),
            patch(
                f"{COORDINATOR}.full_login_sync",
                side_effect=AssertionError("full login must not run"),
            ) as login,
        ):
            _, _, coordinator = await async_setup_coordinator()
            self.assertEqual(gateway.requests, [])

            for expected_token, expected_refresh in (("tok1", "r1"), ("tok2", "r2")):
                # The token enters the pre-expiry margin
                coordinator._token_created -= (
                    coordinator._token_expire - TOKEN_REFRESH_MARGIN_SECONDS + 1
                )
                await coordinator.async_refresh()
                self.assertEqual(coordinator._iot_token, expected_token)
                self.assertEqual(coordinator._refresh_token, expected_refresh)
                self.assertEqual(cloud.list_tokens[-1], expected_token)

            login.assert_not_called()
            # The second refresh sent the refreshToken the first one returned
            self.assertEqual(
                [body["params"]["request"]["refreshToken"] for _, body in gateway.requests],
                ["r", "r1"],
            )
            self.assertTrue(coordinator.last_update_success)
            self.assertTrue(coordinator.data["bulb1"].online)

    async def test_auth_error_renews_via_refresh_token_without_login(self) -> None:
        gateway = FakeSessionGateway()
        cloud = TokenCheckingCloud(gateway, [dict(LIGHT)], LIGHT_PROPS)
        with (
            cloud,
            gateway.patch(),
            patch(
                f"{COORDINATOR}.full_login_sync",
                side_effect=AssertionError("full login must not run"),
            ) as login,
        ):
            _, _, coordinator = await async_setup_coordinator()

            # The cloud stops accepting the iotToken before it is due for renewal
            gateway.current_token = None
            await coordinator.async_refresh()

            login.assert_not_called()
            self.assertEqual(len(gateway.requests), 1)
            self.assertEqual(coordinator._iot_token, "tok1")
            # Rejected once with 401, then retried with the refreshed token
            self.assertEqual(cloud.list_tokens, ["tok", "tok", "tok1"])
            # The session names no gateway: every accepted call went to the default one
            self.assertTrue(cloud.base_urls)
            self.assertEqual(set(cloud.base_urls), {None})
            self.assertTrue(coordinator.last_update_success)
            self.assertTrue(coordinator.data["bulb1"].online)


class YieldingHass(HomeAssistant):
    """Lets other tasks run while a cloud call is in flight, as the executor does."""

    async def async_add_executor_job(self, func, *args):
        await asyncio.sleep(0)
        return func(*args)


class SteeredHass(YieldingHass):
    """Runs `hook(func, args)` before each cloud call, to slip another call in."""

    hook = None

    async def async_add_executor_job(self, func, *args):
        await asyncio.sleep(0)
        if self.hook is not None:
            await self.hook(func, args)
        return func(*args)


class TestRefreshedTokenRefused(unittest.IsolatedAsyncioTestCase):
    """checkOrRefreshSession answers, but the cloud refuses the token it issued (Refs #27)."""

    def setUp(self) -> None:
        self.cloud = FakeCloud([dict(LIGHT)], LIGHT_PROPS)
        self.cloud.valid_tokens = {"tok"}
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)

    def _drop_the_session(self) -> None:
        """The cloud refuses the current token and every token a refresh issues."""
        self.cloud.valid_tokens.clear()
        self.cloud.refreshed_tokens_work = False

    def _end_the_cooldown(self, coordinator) -> None:
        coordinator._last_refresh_failure_mono -= TOKEN_REFRESH_FAILURE_COOLDOWN_SECONDS

    async def test_refused_at_two_polls_in_a_row_means_one_login(self) -> None:
        _, _, coordinator = await async_setup_coordinator()
        self._drop_the_session()

        # First poll: the refreshed token is refused, no login yet
        with self.assertRaises(UpdateFailed):
            await coordinator.async_refresh()
        self.assertEqual(self.cloud.refresh_calls, [("r", "i")])
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")

        # Next poll: refused again, so one login (no second refresh), and the
        # poll succeeds
        await coordinator.async_refresh()

        self.assertEqual(self.cloud.refresh_calls, [("r", "i")])
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertEqual(coordinator._iot_token, "login-token-1")
        self.assertTrue(coordinator.last_update_success)
        self.assertTrue(coordinator.data["bulb1"].online)

        # The login's token is accepted: the next polls renew nothing
        for _ in range(3):
            await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)

    async def test_failed_login_is_reported_and_not_retried_during_the_cooldown(self) -> None:
        _, _, coordinator = await async_setup_coordinator()
        self._drop_the_session()
        self.cloud.login_error = ValueError("Network error: timed out")

        with self.assertRaises(UpdateFailed):
            await coordinator.async_refresh()
        self.assertEqual(self.cloud.login_calls, 0)
        with self.assertRaises(UpdateFailed):
            await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertFalse(coordinator.last_update_success)

        # The next polls, within the cooldown: the device list only, no renewal
        for _ in range(3):
            calls_before = len(self.cloud.base_urls)
            with self.assertRaises(UpdateFailed):
                await coordinator.async_refresh()
            self.assertEqual(len(self.cloud.base_urls), calls_before + 1)
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)

        # After the cooldown the login runs again (the refreshed token is still
        # the current one, refused) and recovers, without a reload
        self.cloud.login_error = None
        self._end_the_cooldown(coordinator)
        await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 2)
        self.assertEqual(coordinator._iot_token, "login-token-2")
        self.assertTrue(coordinator.last_update_success)

    async def test_login_asking_for_a_code_ends_as_it_does_today(self) -> None:
        # At setup (the first refresh) it is an auth failure, as when the
        # refresh fails and the login asks for a code
        self._drop_the_session()
        self.cloud.login_error = NeedSecurityCodeError("code needed")
        with self.assertRaises(ConfigEntryAuthFailed):
            await async_setup_coordinator()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)

        # While running, the login comes at the second poll, the poll fails,
        # and the cooldown holds the next ones
        self.cloud.valid_tokens = {"tok"}
        self.cloud.login_error = None
        _, _, coordinator = await async_setup_coordinator()
        self._drop_the_session()
        self.cloud.login_error = NeedSecurityCodeError("code needed")
        with self.assertRaises(UpdateFailed):
            await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 2)
        self.assertEqual(self.cloud.login_calls, 1)
        for _ in range(3):
            with self.assertRaises(UpdateFailed):
                await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 2)
        self.assertEqual(self.cloud.login_calls, 2)

    async def test_concurrent_calls_share_one_refresh_and_one_login(self) -> None:
        _, _, coordinator = await async_setup_coordinator(YieldingHass())
        self._drop_the_session()

        def three_lists():
            return asyncio.gather(*(
                coordinator._async_call_with_auth_retry(
                    coordinator_module.list_devices_sync, "k", "s",
                    relogin_if_refresh_refused=True,
                )
                for _ in range(3)
            ), return_exceptions=True)

        # First poll: one refresh for all three, its token refused, no login
        results = await three_lists()
        self.assertTrue(all(isinstance(result, AlibabaIoTError) for result in results))
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 0)

        # Next poll: refused again, one login for all three
        results = await three_lists()
        self.assertEqual([len(devices) for devices in results], [1, 1, 1])
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertEqual(coordinator._iot_token, "login-token-1")

    async def test_a_concurrent_refresh_does_not_take_the_login_s_place(self) -> None:
        # While the device list retries with the refreshed token, a command sent
        # with that token is refused first and renews it with a plain refresh.
        # The list must still end in a login, not in a cooldown without one.
        hass = SteeredHass()
        _, _, coordinator = await async_setup_coordinator(hass)
        self._drop_the_session()

        def command(token):
            if token not in self.cloud.valid_tokens:
                raise AlibabaIoTError(401, {"code": 401, "message": "request auth error."})
            return True

        command_errors: list[Exception] = []

        async def hook(func, args):
            if func is not command and args and args[-1] == "refreshed-token-1" and not command_errors:
                try:
                    await coordinator._async_call_with_auth_retry(command)
                except AlibabaIoTError as exc:
                    command_errors.append(exc)

        hass.hook = hook
        for _ in range(2):
            try:
                await coordinator.async_refresh()
            except UpdateFailed:
                pass
            if coordinator.last_update_success:
                break

        self.assertEqual(len(command_errors), 1)  # the race happened
        self.assertEqual(len(self.cloud.refresh_calls), 2)  # the list's and the command's
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertEqual(coordinator._iot_token, "login-token-1")
        self.assertTrue(coordinator.last_update_success)
        self.assertFalse(coordinator._in_refresh_cooldown())

    async def test_token_refused_after_the_login_too_waits_for_the_cooldown(self) -> None:
        _, _, coordinator = await async_setup_coordinator()
        self._drop_the_session()
        self.cloud.login_tokens_work = False

        # A refresh at the first poll, one login and one last try at the next
        for _ in range(2):
            with self.assertRaises(UpdateFailed):
                await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)

        # Not a login at every poll: nothing is renewed before the cooldown ends
        for _ in range(3):
            with self.assertRaises(UpdateFailed):
                await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)

        # After the cooldown: the login's token is refused, so a refresh, then
        # its token refused again at the next poll, so a login
        self._end_the_cooldown(coordinator)
        for _ in range(2):
            with self.assertRaises(UpdateFailed):
                await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 2)
        self.assertEqual(self.cloud.login_calls, 2)

    async def test_a_passing_refusal_of_a_refreshed_token_costs_no_login(self) -> None:
        _, _, coordinator = await async_setup_coordinator()
        self._drop_the_session()

        with self.assertRaises(UpdateFailed):
            await coordinator.async_refresh()
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")

        # The cloud takes the refreshed token at the next poll: no login
        self.cloud.valid_tokens.add("refreshed-token-1")
        await coordinator.async_refresh()
        self.assertTrue(coordinator.last_update_success)
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertFalse(coordinator._refreshed_token_refused)

        # Later the same token is refused (expired): a refresh, not a login
        self.cloud.valid_tokens.discard("refreshed-token-1")
        self.cloud.refreshed_tokens_work = True
        await coordinator.async_refresh()
        self.assertTrue(coordinator.last_update_success)
        self.assertEqual(len(self.cloud.refresh_calls), 2)
        self.assertEqual(self.cloud.login_calls, 0)

    async def test_at_setup_a_refused_refreshed_token_means_a_login_at_once(self) -> None:
        # A failed setup builds a new coordinator, which would only refresh
        # again: the first refresh logs in straight away
        self._drop_the_session()
        _, _, coordinator = await async_setup_coordinator()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertEqual(coordinator._iot_token, "login-token-1")
        self.assertTrue(coordinator.last_update_success)

    async def test_per_device_refusals_never_log_in(self) -> None:
        # Issue #27: the device list takes the token, every per-device call
        # answers 401 whatever the token. A login would change nothing.
        _, _, coordinator = await async_setup_coordinator()
        self.cloud.valid_tokens = None
        self.cloud.get_errors["bulb1"] = AlibabaIoTError(
            401, {"code": 401, "message": "request auth error."}
        )
        self.cloud.set_errors["bulb1"] = self.cloud.get_errors["bulb1"]

        for _ in range(3):
            await coordinator.async_refresh()
            self.assertFalse(coordinator.data["bulb1"].online)
        self.assertFalse(await coordinator.async_set_device_properties("bulb1", {"LightSwitch": 0}))

        # A refresh and a retry for each refused call, as before; never a login
        self.assertEqual(len(self.cloud.refresh_calls), 4)
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertTrue(coordinator.last_update_success)

    async def test_login_token_refused_after_a_failed_refresh_waits_for_the_cooldown(self) -> None:
        # The refresh fails, the login answers, and its token is refused too
        _, _, coordinator = await async_setup_coordinator()
        self.cloud.valid_tokens.clear()
        self.cloud.refresh_error = AlibabaIoTError(20050, {"code": 20050})
        self.cloud.login_tokens_work = False

        with self.assertRaises(UpdateFailed):
            await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)

        # Not a refresh and a login at every poll: nothing before the cooldown ends
        for _ in range(3):
            with self.assertRaises(UpdateFailed):
                await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 1)

        # Then one more refresh and login, and the cooldown again
        self._end_the_cooldown(coordinator)
        for _ in range(2):
            with self.assertRaises(UpdateFailed):
                await coordinator.async_refresh()
        self.assertEqual(len(self.cloud.refresh_calls), 2)
        self.assertEqual(self.cloud.login_calls, 2)

    async def test_login_token_accepted_after_a_failed_refresh_starts_no_cooldown(self) -> None:
        # The usual path is unchanged: refresh fails, the login's token works
        _, _, coordinator = await async_setup_coordinator()
        self.cloud.valid_tokens.clear()
        self.cloud.refresh_error = AlibabaIoTError(20050, {"code": 20050})

        await coordinator.async_refresh()
        self.assertTrue(coordinator.last_update_success)
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertFalse(coordinator._in_refresh_cooldown())


if __name__ == "__main__":
    unittest.main()
