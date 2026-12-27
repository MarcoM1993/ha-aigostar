"""Tests for the account's regional IoT gateway: derivation, host validation, login, and calls."""
from __future__ import annotations

import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from tests.fake_cloud import FakeCloud

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import ConfigEntryAuthFailed  # noqa: E402

from custom_components.aigostar import async_setup_entry  # noqa: E402
from custom_components.aigostar.alibaba_api import (  # noqa: E402
    BASE_URL,
    OA_HOST_FALLBACK,
    AigostarCloud,
    AigostarError,
    AlibabaIoTError,
    iot_base_url_for_oa_host,
    is_valid_iot_base_url,
    normalize_oa_host,
)
from custom_components.aigostar.config_flow import AigostarConfigFlow  # noqa: E402
from custom_components.aigostar.const import (  # noqa: E402
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SESSION,
    DOMAIN,
    SESSION_FROM_CONFIG_FLOW,
    SESSION_REGION_FALLBACK,
)
from custom_components.aigostar.coordinator import (  # noqa: E402
    AigostarCoordinator,
    stored_session,
)
from custom_components.aigostar.diagnostics import (  # noqa: E402
    async_get_config_entry_diagnostics,
)

API = "custom_components.aigostar.alibaba_api"

EU = "https://eu-central-1.api-iot.aliyuncs.com"
US = "https://us-east-1.api-iot.aliyuncs.com"
SG = "https://ap-southeast-1.api-iot.aliyuncs.com"


class TestGatewayForOaHost(unittest.TestCase):
    def test_eu_accounts_keep_the_gateway_they_always_used(self) -> None:
        self.assertEqual(BASE_URL, EU)
        self.assertEqual(iot_base_url_for_oa_host("living-account.eu-central-1.aliyuncs.com"), EU)
        self.assertEqual(iot_base_url_for_oa_host(OA_HOST_FALLBACK), EU)

    def test_each_region_maps_to_its_own_gateway(self) -> None:
        for region in (
            "us-east-1", "us-west-1", "ap-southeast-1", "ap-northeast-1", "eu-west-1",
        ):
            with self.subTest(region=region):
                self.assertEqual(
                    iot_base_url_for_oa_host(f"living-account.{region}.aliyuncs.com"),
                    f"https://{region}.api-iot.aliyuncs.com",
                )

    def test_case_whitespace_scheme_and_port_are_tolerated(self) -> None:
        for host in (
            "  Living-Account.US-EAST-1.aliyuncs.com\n",
            "https://living-account.us-east-1.aliyuncs.com",
            "living-account.us-east-1.aliyuncs.com:443",
        ):
            with self.subTest(host=host):
                self.assertEqual(iot_base_url_for_oa_host(host), US)

    def test_hosts_without_a_region_fall_back_to_eu_with_a_warning(self) -> None:
        for host in (
            "",
            None,
            "living-account.aliyuncs.com",
            "living-account.cn-shanghai.aliyuncs.com",
            "living-account.eu-central.aliyuncs.com",
            "living-account.eu-central-x.aliyuncs.com",
            "living-account.eu-central-\u0661.aliyuncs.com",
            "living-account.us-east-\uff11.aliyuncs.com",
            "evil.example.com/us-east-1",
            "us-east-1x.example.com",
        ):
            with self.subTest(host=host):
                with self.assertLogs(API, level="WARNING") as logs:
                    self.assertEqual(iot_base_url_for_oa_host(host), EU)
                self.assertIn("Could not derive the IoT region", logs.output[0])

    def test_only_the_region_is_taken_from_the_host(self) -> None:
        self.assertEqual(iot_base_url_for_oa_host("us-east-1.attacker.example"), US)

    def test_oa_host_and_iot_base_url_allowlists_reject_ssrf_and_oss_buckets(self) -> None:
        self.assertEqual(
            normalize_oa_host("https://Living-Account.US-EAST-1.aliyuncs.com:443/"),
            "living-account.us-east-1.aliyuncs.com",
        )
        for bad_oa in (
            "",
            "attacker.example.com",
            "http://living-account.us-east-1.aliyuncs.com",
            "user@living-account.us-east-1.aliyuncs.com",
            "living-account.us-east-1.aliyuncs.com/evil",
            "living-account.us-east-1.aliyuncs.com?x=1",
            "bucket.oss-eu-central-1.aliyuncs.com",
        ):
            with self.subTest(bad_oa=bad_oa):
                self.assertIsNone(normalize_oa_host(bad_oa))

        self.assertTrue(is_valid_iot_base_url(US))
        for bad_base in (
            "http://us-east-1.api-iot.aliyuncs.com",
            "https://evil.aliyuncs.com",
            "https://us-east-1.api-iot.aliyuncs.com/extra",
            "https://127.0.0.1:8123",
        ):
            with self.subTest(bad_base=bad_base):
                self.assertFalse(is_valid_iot_base_url(bad_base))


class _AioResponse:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self.status = status
        self.headers: dict[str, str] = {}
        self._raw = json.dumps(payload).encode("utf-8")

    async def __aenter__(self) -> _AioResponse:
        return self

    async def __aexit__(self, *exc_info) -> None:
        return None

    async def read(self) -> bytes:
        return self._raw


class FakeHttpSession:
    """Fake aiohttp.ClientSession recording every URL requested by AigostarCloud."""

    def __init__(self, oa_host: str | None, region_fields: dict | None = None) -> None:
        self.oa_host = oa_host
        self.region_fields = region_fields or {}
        self.urls: list[str] = []

    def request(self, method, url, *, data=None, headers=None, timeout=None, allow_redirects=True):
        url_str = str(url)
        self.urls.append(url_str)
        if url_str.endswith("/living/account/region/get"):
            if self.oa_host is None:
                return _AioResponse({"code": 500, "message": "region lookup failed"})
            return _AioResponse({
                "code": 200,
                "data": {"oaApiGatewayEndpoint": self.oa_host, **self.region_fields},
            })
        if url_str.endswith("/api/prd/loginbyoauth.json"):
            return _AioResponse(
                {"data": {"code": 1, "data": {"loginSuccessResult": {"sid": "sid-123456789"}}}}
            )
        if url_str.endswith("/account/createSessionByAuthCode"):
            return _AioResponse({
                "code": 200,
                "data": {
                    "iotToken": "tok", "refreshToken": "r", "identityId": "i",
                    "iotTokenExpire": 72000,
                },
            })
        if url_str.endswith("/account/checkOrRefreshSession"):
            return _AioResponse({"code": 200, "data": {"iotToken": "tok2", "iotTokenExpire": 72000}})
        if url_str.endswith("/thing/tsl/get"):
            return _AioResponse({"code": 200, "data": {"properties": []}})
        return _AioResponse({"code": 200, "data": {"data": []}})

    async def close(self) -> None:
        pass

    def hosts(self) -> list[str | None]:
        return [urlsplit(url).hostname for url in self.urls]


class TestLoginUsesTheAccountGateway(unittest.IsolatedAsyncioTestCase):
    async def _login(self, http: FakeHttpSession) -> dict:
        cloud = AigostarCloud(http, app_key="k", app_secret="s")  # type: ignore[arg-type]
        uc_login = {"access_token": "a", "user_id": "u"}
        with (
            patch.object(cloud, "_uc_login", return_value=uc_login),
            patch.object(cloud, "_uc_authorize", return_value="authcode-123456"),
        ):
            return await cloud.login("u@example.com", "pw")

    async def test_session_is_created_on_the_regional_gateway_and_reported(self) -> None:
        http = FakeHttpSession("living-account.us-east-1.aliyuncs.com")
        session = await self._login(http)

        self.assertEqual(session["apiBaseUrl"], US)
        self.assertNotIn(SESSION_REGION_FALLBACK, session)
        self.assertEqual(session["iotToken"], "tok")
        self.assertEqual(http.urls[-1], f"{US}/account/createSessionByAuthCode")
        self.assertEqual(
            http.hosts()[:2],
            ["api.link.aliyun.com", "living-account.us-east-1.aliyuncs.com"],
        )

    async def test_eu_login_is_unchanged(self) -> None:
        http = FakeHttpSession("living-account.eu-central-1.aliyuncs.com")
        session = await self._login(http)

        self.assertEqual(session["apiBaseUrl"], EU)
        self.assertNotIn(SESSION_REGION_FALLBACK, session)
        self.assertEqual(http.urls[-1], f"{EU}/account/createSessionByAuthCode")

    async def test_region_answer_is_logged_at_debug_level_and_not_used(self) -> None:
        http = FakeHttpSession(
            "living-account.us-east-1.aliyuncs.com",
            {
                "regionId": "us-east-1",
                "apiGatewayEndpoint": "api-iot.us-east-1.example",
                "identityId": "identity-of-the-account",
            },
        )
        with self.assertLogs(API, level="DEBUG") as logs:
            session = await self._login(http)

        lines = [line for line in logs.output if "Region discovery: regionId=" in line]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("DEBUG:"))
        self.assertIn("regionId='us-east-1'", lines[0])
        self.assertIn("apiGatewayEndpoint='api-iot.us-east-1.example'", lines[0])
        self.assertNotIn("identity-of-the-account", "\n".join(logs.output))
        self.assertEqual(session["apiBaseUrl"], US)
        self.assertEqual(http.urls[-1], f"{US}/account/createSessionByAuthCode")

    async def test_failed_or_untrusted_region_discovery_falls_back_to_eu(self) -> None:
        for oa_host in (None, "", "evil.attacker.example"):
            with self.subTest(oa_host=oa_host):
                http = FakeHttpSession(oa_host)
                with self.assertLogs(API, level="WARNING"):
                    session = await self._login(http)

                self.assertEqual(session["apiBaseUrl"], EU)
                self.assertIs(session[SESSION_REGION_FALLBACK], True)
                self.assertEqual(http.hosts()[1], OA_HOST_FALLBACK)
                self.assertEqual(http.urls[-1], f"{EU}/account/createSessionByAuthCode")


class TestApiCallsGoToTheGivenGateway(unittest.IsolatedAsyncioTestCase):
    async def _run_calls(self, **kw) -> list[tuple[str, list[str]]]:
        out = []
        for path, fn in (
            ("/uc/listBindingByAccount", lambda c: c.list_devices("tok", **kw)),
            ("/thing/properties/get", lambda c: c.get_properties("d", "tok", **kw)),
            ("/thing/properties/set", lambda c: c.set_properties("d", {"LightSwitch": 1}, "tok", **kw)),
            ("/thing/tsl/get", lambda c: c.get_tsl("d", "tok", **kw)),
            ("/account/checkOrRefreshSession", lambda c: c.refresh_session("r", "i", **kw)),
        ):
            http = FakeHttpSession(None)
            cloud = AigostarCloud(http, app_key="k", app_secret="s")  # type: ignore[arg-type]
            await fn(cloud)
            out.append((path, http.urls))
        return out

    async def test_regional_gateway(self) -> None:
        for path, urls in await self._run_calls(base_url=SG):
            self.assertEqual(urls, [f"{SG}{path}"])

    async def test_default_gateway_without_one(self) -> None:
        for path, urls in await self._run_calls():
            self.assertEqual(urls, [f"{EU}{path}"])

    async def test_invalid_base_url_is_refused_before_network_io(self) -> None:
        http = FakeHttpSession(None)
        cloud = AigostarCloud(http, app_key="k", app_secret="s")  # type: ignore[arg-type]
        with self.assertRaises(AigostarError):
            await cloud.list_devices("tok", base_url="https://attacker.aliyuncs.com")
        self.assertEqual(http.urls, [])


def _stored(age: float, **fields) -> dict:
    return {
        "iotToken": "stored-token",
        "refreshToken": "stored-refresh",
        "identityId": "identity-1",
        "iotTokenExpire": 72000,
        "issuedAt": time.time() - age,
        **fields,
    }


def _entry(data: dict) -> ConfigEntry:
    return ConfigEntry(
        entry_id="region_entry",
        data={CONF_EMAIL: "u@example.com", **data},
    )


async def _setup(entry: ConfigEntry) -> tuple[HomeAssistant, AigostarCoordinator]:
    hass = HomeAssistant()
    hass.config_entries.async_add(entry)
    await async_setup_entry(hass, entry)
    return hass, hass.data[DOMAIN][entry.entry_id]


class TestCoordinatorAndStoredSessionGateway(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.cloud = FakeCloud(
            [{"iotId": "bulb", "nickName": "Desk", "productKey": "pk", "status": 1}],
            {"bulb": {"LightSwitch": 1}},
        )
        self.cloud.tsl = {"pk": {"properties": []}}
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)

    async def test_every_call_goes_to_the_login_gateway(self) -> None:
        entry = _entry({CONF_SESSION: _stored(age=600, apiBaseUrl=US)})
        hass, coordinator = await _setup(entry)

        sent = await coordinator.async_set_device_properties("bulb", {"LightSwitch": 0})
        self.assertTrue(sent)
        diag = await async_get_config_entry_diagnostics(hass, entry)

        coordinator._token_created -= 71000
        await coordinator.async_refresh()

        self.assertEqual(set(self.cloud.base_urls), {US})
        self.assertEqual(coordinator.api_base_url, US)
        self.assertEqual(diag["iot_gateway"], "us-east-1.api-iot.aliyuncs.com")

    async def test_restart_of_a_non_eu_account_stays_on_its_gateway(self) -> None:
        entry = _entry({CONF_SESSION: _stored(age=71000, apiBaseUrl=US)})
        _, coordinator = await _setup(entry)

        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(set(self.cloud.base_urls), {US})
        self.assertEqual(coordinator.api_base_url, US)
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "refreshed-token-1")
        self.assertEqual(stored["apiBaseUrl"], US)

    async def test_new_non_eu_entry_is_set_up_on_its_gateway(self) -> None:
        self.cloud.login_api_base_url = US
        flow = AigostarConfigFlow()
        flow.hass = HomeAssistant()
        result = await flow.async_step_user({CONF_EMAIL: "u@example.com", CONF_PASSWORD: "pw"})

        self.assertEqual(result["data"][CONF_SESSION]["apiBaseUrl"], US)
        self.cloud.base_urls.clear()
        _, coordinator = await _setup(_entry(result["data"]))
        self.assertEqual(coordinator._iot_token, "login-token-1")
        self.assertEqual(set(self.cloud.base_urls), {US})

    async def test_session_stored_without_a_gateway_stays_on_eu(self) -> None:
        entry = _entry({CONF_SESSION: _stored(age=71000)})
        hass, coordinator = await _setup(entry)
        diag = await async_get_config_entry_diagnostics(hass, entry)

        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(set(self.cloud.base_urls), {None})
        self.assertEqual(coordinator.api_base_url, EU)
        self.assertEqual(diag["iot_gateway"], "eu-central-1.api-iot.aliyuncs.com")
        self.assertNotIn("apiBaseUrl", entry.data[CONF_SESSION])

    async def test_tampered_stored_gateway_is_rejected_and_triggers_reauth(self) -> None:
        entry = _entry({CONF_SESSION: _stored(age=60, apiBaseUrl="https://evil.example.com")})
        self.assertIsNone(stored_session(entry.data))
        with self.assertRaises(ConfigEntryAuthFailed):
            await _setup(entry)


if __name__ == "__main__":
    unittest.main()
