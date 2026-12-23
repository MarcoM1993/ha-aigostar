"""Tests for the account's regional IoT gateway: derivation, login and every later call."""
from __future__ import annotations

import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from tests.fake_cloud import FakeCloud

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.aigostar import async_setup_entry  # noqa: E402
from custom_components.aigostar.alibaba_api import (  # noqa: E402
    BASE_URL,
    OA_HOST_FALLBACK,
    AlibabaIoTError,
    full_login_sync,
    get_device_properties_sync,
    get_thing_tsl_sync,
    iot_base_url_for_oa_host,
    list_devices_sync,
    refresh_iot_token_sync,
    set_device_properties_sync,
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
COORDINATOR = "custom_components.aigostar.coordinator"
FLOW = "custom_components.aigostar.config_flow"

EU = "https://eu-central-1.api-iot.aliyuncs.com"
US = "https://us-east-1.api-iot.aliyuncs.com"
SG = "https://ap-southeast-1.api-iot.aliyuncs.com"


class TestGatewayForOaHost(unittest.TestCase):
    def test_eu_accounts_keep_the_gateway_they_always_used(self) -> None:
        self.assertEqual(BASE_URL, EU)
        self.assertEqual(iot_base_url_for_oa_host("living-account.eu-central-1.aliyuncs.com"), EU)
        # Region discovery failing falls back to the EU OA host, and so to the EU gateway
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
            "living-account.cn-shanghai.aliyuncs.com",  # no numbered region id
            "living-account.eu-central.aliyuncs.com",
            "living-account.eu-central-x.aliyuncs.com",
            # Digits other than ASCII 0-9 are not a region id
            "living-account.eu-central-\u0661.aliyuncs.com",  # ARABIC-INDIC DIGIT ONE
            "living-account.us-east-\uff11.aliyuncs.com",  # FULLWIDTH DIGIT ONE
            "evil.example.com/us-east-1",
            "us-east-1x.example.com",
        ):
            with self.subTest(host=host):
                with self.assertLogs(API, level="WARNING") as logs:
                    self.assertEqual(iot_base_url_for_oa_host(host), EU)
                self.assertIn("Could not derive the IoT region", logs.output[0])

    def test_only_the_region_is_taken_from_the_host(self) -> None:
        # Whatever the host, the gateway stays an Alibaba IoT gateway
        self.assertEqual(iot_base_url_for_oa_host("us-east-1.attacker.example"), US)


class _Response:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode()

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc_info) -> None:
        return None

    def read(self) -> bytes:
        return self._raw


class FakeHttp:
    """Answers the region, OA login and IoT gateway requests; records every URL."""

    def __init__(self, oa_host: str | None, region_fields: dict | None = None) -> None:
        self.oa_host = oa_host
        # Other fields of the region answer
        self.region_fields = region_fields or {}
        self.urls: list[str] = []

    def urlopen(self, req, timeout=None):
        url = req.full_url
        self.urls.append(url)
        if url.endswith("/living/account/region/get"):
            if self.oa_host is None:
                return _Response({"code": 500, "message": "region lookup failed"})
            return _Response({
                "code": 200,
                "data": {"oaApiGatewayEndpoint": self.oa_host, **self.region_fields},
            })
        if url.endswith("/api/prd/loginbyoauth.json"):
            return _Response(
                {"data": {"code": 1, "data": {"loginSuccessResult": {"sid": "sid-123456789"}}}}
            )
        if url.endswith("/account/createSessionByAuthCode"):
            return _Response({
                "code": 200,
                "data": {
                    "iotToken": "tok", "refreshToken": "r", "identityId": "i",
                    "iotTokenExpire": 72000,
                },
            })
        if url.endswith("/account/checkOrRefreshSession"):
            return _Response({"code": 200, "data": {"iotToken": "tok2", "iotTokenExpire": 72000}})
        if url.endswith("/thing/tsl/get"):
            return _Response({"code": 200, "data": {"properties": []}})
        return _Response({"code": 200, "data": {"data": []}})

    def hosts(self) -> list[str]:
        return [urlsplit(url).hostname for url in self.urls]

    def __enter__(self) -> FakeHttp:
        self._patch = patch(f"{API}.urllib.request.urlopen", side_effect=self.urlopen)
        self._patch.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self._patch.stop()


class TestLoginUsesTheAccountGateway(unittest.TestCase):
    def _login(self, http: FakeHttp) -> dict:
        uc_login = {"access_token": "a", "user_id": "u"}
        with http, \
                patch(f"{API}._uc_login_sync", return_value=uc_login), \
                patch(f"{API}._uc_authorize_sync", return_value="authcode-123456"):
            return full_login_sync("u@example.com", "pw", "k", "s")

    def test_session_is_created_on_the_regional_gateway_and_reported(self) -> None:
        http = FakeHttp("living-account.us-east-1.aliyuncs.com")
        session = self._login(http)

        self.assertEqual(session["apiBaseUrl"], US)
        self.assertNotIn(SESSION_REGION_FALLBACK, session)
        self.assertEqual(session["iotToken"], "tok")
        self.assertEqual(http.urls[-1], f"{US}/account/createSessionByAuthCode")
        self.assertEqual(http.hosts()[:2], [
            "api.link.aliyun.com", "living-account.us-east-1.aliyuncs.com",
        ])

    def test_eu_login_is_unchanged(self) -> None:
        http = FakeHttp("living-account.eu-central-1.aliyuncs.com")
        session = self._login(http)

        self.assertEqual(session["apiBaseUrl"], EU)
        # The fallback host is the EU host, but a discovered region is no fallback
        self.assertNotIn(SESSION_REGION_FALLBACK, session)
        self.assertEqual(http.urls[-1], f"{EU}/account/createSessionByAuthCode")

    def test_region_answer_is_logged_at_debug_level_and_not_used(self) -> None:
        http = FakeHttp("living-account.us-east-1.aliyuncs.com", {
            "regionId": "us-east-1",
            "apiGatewayEndpoint": "api-iot.us-east-1.example",
            "identityId": "identity-of-the-account",
        })
        with self.assertLogs(API, level="DEBUG") as logs:
            session = self._login(http)

        lines = [line for line in logs.output if "Region discovery: regionId=" in line]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("DEBUG:"))
        self.assertIn("regionId='us-east-1'", lines[0])
        self.assertIn("apiGatewayEndpoint='api-iot.us-east-1.example'", lines[0])
        self.assertNotIn("identity-of-the-account", "\n".join(logs.output))
        # The gateway still comes from the OA host
        self.assertEqual(session["apiBaseUrl"], US)
        self.assertEqual(http.urls[-1], f"{US}/account/createSessionByAuthCode")

    def test_failed_region_discovery_keeps_the_eu_gateway_and_says_so(self) -> None:
        # The region API answering an error, or answering no OA host
        for oa_host in (None, ""):
            with self.subTest(oa_host=oa_host):
                http = FakeHttp(oa_host)
                with self.assertLogs(API, level="WARNING"):
                    session = self._login(http)

                self.assertEqual(session["apiBaseUrl"], EU)
                self.assertIs(session[SESSION_REGION_FALLBACK], True)
                self.assertEqual(http.hosts()[1], OA_HOST_FALLBACK)
                self.assertEqual(http.urls[-1], f"{EU}/account/createSessionByAuthCode")


class TestApiCallsGoToTheGivenGateway(unittest.TestCase):
    CALLS = (
        ("/uc/listBindingByAccount", lambda **kw: list_devices_sync("k", "s", "tok", **kw)),
        (
            "/thing/properties/get",
            lambda **kw: get_device_properties_sync("d", "k", "s", "tok", **kw),
        ),
        (
            "/thing/properties/set",
            lambda **kw: set_device_properties_sync("d", {"LightSwitch": 1}, "k", "s", "tok", **kw),
        ),
        ("/thing/tsl/get", lambda **kw: get_thing_tsl_sync("d", "k", "s", "tok", **kw)),
        (
            "/account/checkOrRefreshSession",
            lambda **kw: refresh_iot_token_sync("r", "i", "k", "s", **kw),
        ),
    )

    def test_regional_gateway(self) -> None:
        for path, call in self.CALLS:
            with self.subTest(path=path), FakeHttp(None) as http:
                call(base_url=SG)
                self.assertEqual(http.urls, [f"{SG}{path}"])

    def test_default_gateway_without_one(self) -> None:
        for path, call in self.CALLS:
            with self.subTest(path=path), FakeHttp(None) as http:
                call()
                self.assertEqual(http.urls, [f"{EU}{path}"])


class GatewayRecorder:
    """Fake IoT calls that record the gateway each one was sent to (None: default)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.expired_tokens: set[str] = set()
        self.refresh_session: dict | Exception = {"iotToken": "tok2", "iotTokenExpire": 7200}
        self.login_session: dict = {}

    def _check(self, name: str, iot_token: str, base_url: str | None) -> None:
        self.calls.append((name, base_url))
        if iot_token in self.expired_tokens:
            raise AlibabaIoTError(401, {"code": 401, "message": "request auth error."})

    def list_devices(self, app_key, app_secret, iot_token, base_url=None):
        self._check("list", iot_token, base_url)
        return [{"iotId": "bulb", "nickName": "Desk", "productKey": "pk", "status": 1}]

    def get_props(self, iot_id, app_key, app_secret, iot_token, base_url=None):
        self._check("get", iot_token, base_url)
        return {"LightSwitch": 1}

    def set_props(self, iot_id, items, app_key, app_secret, iot_token, base_url=None):
        self._check("set", iot_token, base_url)

    def get_tsl(self, iot_id, app_key, app_secret, iot_token, base_url=None):
        self._check("tsl", iot_token, base_url)
        return "1.0.2", {"properties": []}

    def refresh(self, refresh_token, identity_id, app_key, app_secret, base_url=None):
        self.calls.append(("refresh", base_url))
        if isinstance(self.refresh_session, Exception):
            raise self.refresh_session
        return dict(self.refresh_session)

    def login(self, email, password, app_key, app_secret):
        self.calls.append(("login", None))
        return dict(self.login_session)

    def gateways(self, name: str) -> list[str | None]:
        return [base_url for call, base_url in self.calls if call == name]

    def __enter__(self) -> GatewayRecorder:
        self._patches = [
            patch(f"{COORDINATOR}.list_devices_sync", side_effect=self.list_devices),
            patch(f"{COORDINATOR}.get_device_properties_sync", side_effect=self.get_props),
            patch(f"{COORDINATOR}.set_device_properties_sync", side_effect=self.set_props),
            patch(f"{COORDINATOR}.get_thing_tsl_sync", side_effect=self.get_tsl),
            patch(f"{COORDINATOR}.refresh_iot_token_sync", side_effect=self.refresh),
            patch(f"{COORDINATOR}.full_login_sync", side_effect=self.login),
        ]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc_info) -> None:
        for p in self._patches:
            p.stop()


def _coordinator(session: dict) -> tuple[HomeAssistant, ConfigEntry, AigostarCoordinator]:
    hass = HomeAssistant()
    entry = ConfigEntry(entry_id="region_entry", data={"email": "u@example.com"})
    coordinator = AigostarCoordinator(
        hass, entry,
        email="u@example.com", password="pw", app_key="k", app_secret="s",
        session=session,
    )
    hass.data[DOMAIN] = {entry.entry_id: coordinator}
    return hass, entry, coordinator


class TestCoordinatorUsesTheAccountGateway(unittest.IsolatedAsyncioTestCase):
    async def test_every_call_goes_to_the_login_gateway(self) -> None:
        with GatewayRecorder() as cloud:
            hass, entry, coordinator = _coordinator(
                {"iotToken": "tok", "refreshToken": "r", "identityId": "i", "apiBaseUrl": US},
            )
            await coordinator.async_config_entry_first_refresh()
            sent = await coordinator.async_set_device_properties("bulb", {"LightSwitch": 0})
            self.assertTrue(sent)
            diag = await async_get_config_entry_diagnostics(hass, entry)

            # A proactive refresh goes to the same gateway, and its answer
            # (which carries none) keeps it
            coordinator._token_created -= 7000
            await coordinator.async_refresh()

        self.assertEqual({base_url for _, base_url in cloud.calls}, {US})
        self.assertEqual(
            {name for name, _ in cloud.calls}, {"list", "get", "set", "tsl", "refresh"},
        )
        self.assertEqual(coordinator.api_base_url, US)
        self.assertEqual(diag["iot_gateway"], "us-east-1.api-iot.aliyuncs.com")

    async def test_relogin_moves_calls_to_the_gateway_it_reports(self) -> None:
        with GatewayRecorder() as cloud:
            _, _, coordinator = _coordinator(
                {"iotToken": "tok", "refreshToken": "r", "identityId": "i", "apiBaseUrl": US},
            )
            cloud.expired_tokens.add("tok")
            cloud.refresh_session = AlibabaIoTError(20050, {"code": 20050})
            cloud.login_session = {"iotToken": "tok3", "iotTokenExpire": 7200, "apiBaseUrl": SG}
            await coordinator.async_config_entry_first_refresh()

        self.assertEqual(cloud.calls[:4], [
            ("list", US), ("refresh", US), ("login", None), ("list", SG),
        ])
        self.assertEqual(cloud.gateways("get"), [SG])
        self.assertEqual(coordinator.api_base_url, SG)

    async def test_session_without_gateway_uses_the_default(self) -> None:
        with GatewayRecorder() as cloud:
            hass, entry, coordinator = _coordinator({"iotToken": "tok"})
            await coordinator.async_config_entry_first_refresh()
            diag = await async_get_config_entry_diagnostics(hass, entry)

        self.assertEqual({base_url for _, base_url in cloud.calls}, {None})
        self.assertEqual(coordinator.api_base_url, EU)
        self.assertEqual(diag["iot_gateway"], "eu-central-1.api-iot.aliyuncs.com")


class TestConfigFlowListsDevicesOnTheAccountGateway(unittest.IsolatedAsyncioTestCase):
    async def test_devices_are_listed_where_the_session_was_created(self) -> None:
        flow = AigostarConfigFlow()
        flow.hass = HomeAssistant()
        session = {"iotToken": "tok", "apiBaseUrl": US}
        with patch(f"{FLOW}.full_login_sync", return_value=session), \
                patch(f"{FLOW}.list_devices_sync", return_value=[{"iotId": "a"}]) as list_devices:
            result = await flow.async_step_user({"email": "u@example.com", "password": "pw"})

        self.assertEqual(result["type"], "create_entry")
        list_devices.assert_called_once()
        self.assertEqual(list_devices.call_args.args[3], US)


def _stored(age: float, **fields) -> dict:
    """A session as an earlier run kept it in the config entry, issued age seconds ago."""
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
        data={CONF_EMAIL: "u@example.com", CONF_PASSWORD: "pw", **data},
    )


async def _setup(entry: ConfigEntry) -> AigostarCoordinator:
    """Set the entry up as a Home Assistant start does."""
    hass = HomeAssistant()
    await async_setup_entry(hass, entry)
    return hass.data[DOMAIN][entry.entry_id]


class TestStoredSessionKeepsTheGateway(unittest.IsolatedAsyncioTestCase):
    """The gateway is stored with the session: a restart must not move a session off its region."""

    def setUp(self) -> None:
        self.cloud = FakeCloud(
            [{"iotId": "bulb", "nickName": "Desk", "status": 1}], {"bulb": {"LightSwitch": 1}},
        )
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)

    async def test_restart_of_a_non_eu_account_stays_on_its_gateway(self) -> None:
        # Past the renewal margin (1800 s of a 72000 s token): one refresh at setup
        entry = _entry({CONF_SESSION: _stored(age=71000, apiBaseUrl=US)})
        coordinator = await _setup(entry)

        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertGreater(len(self.cloud.base_urls), 1)
        self.assertEqual(set(self.cloud.base_urls), {US})
        self.assertEqual(coordinator.api_base_url, US)
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "refreshed-token-1")
        self.assertEqual(stored["apiBaseUrl"], US)

        # The next start reuses the refreshed session, on the same gateway
        self.cloud.base_urls.clear()
        coordinator = await _setup(entry)
        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(coordinator._iot_token, "refreshed-token-1")
        self.assertEqual(set(self.cloud.base_urls), {US})

    async def test_new_non_eu_entry_is_set_up_on_its_gateway(self) -> None:
        flow = AigostarConfigFlow()
        flow.hass = HomeAssistant()
        session = {**self.cloud._new_session("flow-token", "flow-refresh"), "apiBaseUrl": US}
        with patch(f"{FLOW}.full_login_sync", return_value=session), \
                patch(f"{FLOW}.list_devices_sync", return_value=self.cloud.devices):
            result = await flow.async_step_user({CONF_EMAIL: "u@example.com", CONF_PASSWORD: "pw"})

        self.assertEqual(result["data"][CONF_SESSION]["apiBaseUrl"], US)
        coordinator = await _setup(_entry(result["data"]))
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(coordinator._iot_token, "flow-token")
        self.assertEqual(set(self.cloud.base_urls), {US})

    async def test_session_stored_without_a_gateway_stays_on_eu(self) -> None:
        # Every session stored before the gateway was kept was created on
        # eu-central-1: it is used there, refreshed there, and not migrated
        entry = _entry({CONF_SESSION: _stored(age=71000)})
        coordinator = await _setup(entry)

        self.assertEqual(len(self.cloud.refresh_calls), 1)
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(set(self.cloud.base_urls), {None})
        self.assertEqual(coordinator.api_base_url, EU)
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "refreshed-token-1")
        self.assertNotIn("apiBaseUrl", stored)


class TestFallbackGatewayIsNotKept(unittest.IsolatedAsyncioTestCase):
    """A gateway guessed after a failed region discovery lasts one run: the next start logs in again."""

    def setUp(self) -> None:
        self.cloud = FakeCloud(
            [{"iotId": "bulb", "nickName": "Desk", "status": 1}], {"bulb": {"LightSwitch": 1}},
        )
        self.cloud.__enter__()
        self.addCleanup(self.cloud.__exit__, None, None, None)

    async def test_restart_logs_in_again_instead_of_reusing_it(self) -> None:
        entry = _entry({
            CONF_SESSION: _stored(age=600, apiBaseUrl=EU, **{SESSION_REGION_FALLBACK: True}),
        })
        coordinator = await _setup(entry)

        # Not reused, not even refreshed: a full login, which retries the discovery
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertEqual(self.cloud.refresh_calls, [])
        self.assertEqual(coordinator._iot_token, "login-token-1")
        stored = entry.data[CONF_SESSION]
        self.assertEqual(stored["iotToken"], "login-token-1")
        self.assertNotIn(SESSION_REGION_FALLBACK, stored)

        # That login found the region: the next start reuses its session
        await _setup(entry)
        self.assertEqual(self.cloud.login_calls, 1)

    async def test_mark_survives_a_refresh_and_goes_with_a_new_login(self) -> None:
        _, entry, coordinator = _coordinator({
            "iotToken": "tok", "refreshToken": "r", "identityId": "i",
            "apiBaseUrl": EU, SESSION_REGION_FALLBACK: True,
        })
        self.assertTrue(entry.data[CONF_SESSION][SESSION_REGION_FALLBACK])
        self.assertIsNone(stored_session(entry.data))

        # A refresh renews the token on the same guessed gateway: still not reused
        await coordinator._async_force_refresh_token("tok")
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "refreshed-token-1")
        self.assertTrue(entry.data[CONF_SESSION][SESSION_REGION_FALLBACK])
        self.assertIsNone(stored_session(entry.data))

        # A full login replaces the whole session, the mark included
        self.cloud.refresh_error = AlibabaIoTError(20050, {"code": 20050})
        await coordinator._async_force_refresh_token("refreshed-token-1")
        self.assertEqual(entry.data[CONF_SESSION]["iotToken"], "login-token-1")
        self.assertNotIn(SESSION_REGION_FALLBACK, entry.data[CONF_SESSION])
        self.assertIsNotNone(stored_session(entry.data))

    async def test_new_entry_reuses_the_flow_session_and_the_next_start_logs_in(self) -> None:
        # The config flow's login could not discover the region
        flow = AigostarConfigFlow()
        flow.hass = HomeAssistant()
        session = {
            **self.cloud._new_session("flow-token", "flow-refresh"),
            "apiBaseUrl": EU,
            SESSION_REGION_FALLBACK: True,
        }
        with patch(f"{FLOW}.full_login_sync", return_value=session), \
                patch(f"{FLOW}.list_devices_sync", return_value=self.cloud.devices):
            result = await flow.async_step_user({CONF_EMAIL: "u@example.com", CONF_PASSWORD: "pw"})
        self.assertEqual(result["type"], "create_entry")
        self.assertIs(result["data"][CONF_SESSION][SESSION_REGION_FALLBACK], True)

        # The setup right after the flow uses the session the flow created: no
        # second login, which could ask for a verification code
        entry = _entry(result["data"])
        coordinator = await _setup(entry)
        self.assertEqual(self.cloud.login_calls, 0)
        self.assertEqual(self.cloud.refresh_calls, [])
        self.assertEqual(coordinator._iot_token, "flow-token")
        self.assertTrue(coordinator.data["bulb"].online)
        # Stored again still marked as a fallback, no longer as the flow's
        stored = entry.data[CONF_SESSION]
        self.assertIs(stored[SESSION_REGION_FALLBACK], True)
        self.assertNotIn(SESSION_FROM_CONFIG_FLOW, stored)
        self.assertIsNone(stored_session(entry.data))

        # A later start logs in again, once, and that login finds the region
        coordinator = await _setup(entry)
        self.assertEqual(self.cloud.login_calls, 1)
        self.assertEqual(self.cloud.refresh_calls, [])
        self.assertEqual(coordinator._iot_token, "login-token-1")
        self.assertNotIn(SESSION_REGION_FALLBACK, entry.data[CONF_SESSION])

        # Its session is reused from then on
        await _setup(entry)
        self.assertEqual(self.cloud.login_calls, 1)

    async def test_any_other_fallback_session_means_a_login_however_recent(self) -> None:
        # Only the config flow's mark lets setup reuse a fallback session, not
        # its age: a reload right after a run retries the discovery as well
        for age in (0, 600, 7 * 86400):
            with self.subTest(age=age):
                self.cloud.login_calls = 0
                entry = _entry({
                    CONF_SESSION: _stored(age=age, apiBaseUrl=EU, **{SESSION_REGION_FALLBACK: True}),
                })
                coordinator = await _setup(entry)
                self.assertEqual(self.cloud.login_calls, 1)
                self.assertEqual(coordinator._iot_token, "login-token-1")


if __name__ == "__main__":
    unittest.main()
