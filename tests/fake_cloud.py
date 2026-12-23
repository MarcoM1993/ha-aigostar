"""A fake Alibaba Cloud IoT account for platform tests."""
from __future__ import annotations

from contextlib import ExitStack
from typing import Any
from unittest.mock import patch

from tests.ha_stubs import install_ha_stubs

install_ha_stubs()

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from custom_components.aigostar.alibaba_api import AlibabaIoTError  # noqa: E402
from custom_components.aigostar.const import DOMAIN  # noqa: E402
from custom_components.aigostar.coordinator import AigostarCoordinator  # noqa: E402

COORDINATOR = "custom_components.aigostar.coordinator"
SETUP = "custom_components.aigostar"


class FakeCloud:
    """Devices and TSL shadows of one AigoSmart account, plus a log of commands."""

    def __init__(self, devices: list[dict[str, Any]], props: dict[str, dict[str, Any]]):
        self.devices = devices
        self.props = props
        self.set_calls: list[tuple[str, dict[str, Any]]] = []
        self.set_errors: dict[str, Exception] = {}
        self.get_errors: dict[str, Exception] = {}
        # TSL per productKey, or the error reading it raises; tsl_api_ver is the
        # apiVer the fake reports as the one that answered
        self.tsl: dict[str, Any] = {}
        self.tsl_api_ver = "1.0.2"
        self.tsl_errors: dict[str, Exception] = {}
        self.tsl_calls: list[str] = []
        # Session: the iotTokens the device list accepts (None: any), and the
        # error a token refresh or a full login raises instead of answering
        self.valid_tokens: set[str] | None = None
        self.refresh_error: Exception | None = None
        self.login_error: Exception | None = None
        self.refresh_calls: list[tuple[str, str]] = []
        self.login_calls = 0
        # Fields a token refresh leaves out of its answer
        self.refresh_leaves_out: set[str] = set()
        # False: a refresh (or a login) answers, but with valid_tokens set the
        # device list refuses the iotToken it issued
        self.refreshed_tokens_work = True
        self.login_tokens_work = True
        # The base_url (IoT gateway) of each call that carries the iotToken, in
        # order; None for a call sent to the API client's default gateway
        self.base_urls: list[str | None] = []
        self._stack: ExitStack | None = None

    def _new_session(
        self, iot_token: str, refresh_token: str, accepted: bool = True
    ) -> dict[str, Any]:
        if accepted and self.valid_tokens is not None:
            self.valid_tokens.add(iot_token)
        return {
            "iotToken": iot_token,
            "iotTokenExpire": 72000,
            "refreshToken": refresh_token,
            "refreshTokenExpire": 720000,
            "identityId": "identity-1",
        }

    def _refresh(self, refresh_token, identity_id, app_key, app_secret, base_url=None, **_kwargs):
        self.refresh_calls.append((refresh_token, identity_id))
        self.base_urls.append(base_url)
        if self.refresh_error is not None:
            raise self.refresh_error
        n = len(self.refresh_calls)
        session = self._new_session(
            f"refreshed-token-{n}", f"refreshed-refresh-{n}", self.refreshed_tokens_work
        )
        return {k: v for k, v in session.items() if k not in self.refresh_leaves_out}

    def _login(self, email, password, app_key, app_secret, security_code="", **_kwargs):
        self.login_calls += 1
        if self.login_error is not None:
            raise self.login_error
        n = self.login_calls
        return self._new_session(f"login-token-{n}", f"login-refresh-{n}", self.login_tokens_work)

    def _list_devices(self, app_key, app_secret, iot_token, base_url=None):
        self.base_urls.append(base_url)
        if self.valid_tokens is not None and iot_token not in self.valid_tokens:
            raise AlibabaIoTError(401, {"code": 401, "message": "request auth error."})
        return [dict(dev) for dev in self.devices]

    def _get_props(self, iot_id, app_key, app_secret, iot_token, base_url=None):
        self.base_urls.append(base_url)
        if iot_id in self.get_errors:
            raise self.get_errors[iot_id]
        return dict(self.props.get(iot_id, {}))

    def _get_tsl(self, iot_id, app_key, app_secret, iot_token, base_url=None):
        self.base_urls.append(base_url)
        self.tsl_calls.append(iot_id)
        product_key = next(
            (dev.get("productKey") for dev in self.devices if dev.get("iotId") == iot_id),
            None,
        )
        if product_key in self.tsl_errors:
            raise self.tsl_errors[product_key]
        return self.tsl_api_ver, self.tsl.get(product_key)

    def _set_props(self, iot_id, items, app_key, app_secret, iot_token, base_url=None):
        self.base_urls.append(base_url)
        if iot_id in self.set_errors:
            raise self.set_errors[iot_id]
        self.set_calls.append((iot_id, dict(items)))

    def __enter__(self) -> FakeCloud:
        self._stack = ExitStack()
        self._stack.enter_context(
            patch(f"{COORDINATOR}.list_devices_sync", side_effect=self._list_devices)
        )
        self._stack.enter_context(
            patch(f"{COORDINATOR}.get_device_properties_sync", side_effect=self._get_props)
        )
        self._stack.enter_context(
            patch(f"{COORDINATOR}.set_device_properties_sync", side_effect=self._set_props)
        )
        self._stack.enter_context(
            patch(f"{COORDINATOR}.get_thing_tsl_sync", side_effect=self._get_tsl)
        )
        self._stack.enter_context(
            patch(f"{COORDINATOR}.refresh_iot_token_sync", side_effect=self._refresh)
        )
        for module in (COORDINATOR, SETUP):
            self._stack.enter_context(
                patch(f"{module}.full_login_sync", side_effect=self._login)
            )
        return self

    def __exit__(self, *exc_info) -> None:
        assert self._stack is not None
        self._stack.close()


async def async_setup_coordinator(
    hass: HomeAssistant | None = None,
) -> tuple[HomeAssistant, ConfigEntry, AigostarCoordinator]:
    """Create a coordinator for the fake account and run its first refresh."""
    hass = hass or HomeAssistant()
    entry = ConfigEntry(entry_id="test_entry")
    coordinator = AigostarCoordinator(
        hass,
        entry,
        email="u@example.com",
        password="pw",
        app_key="k",
        app_secret="s",
        session={"iotToken": "tok", "refreshToken": "r", "identityId": "i"},
    )
    await coordinator.async_config_entry_first_refresh()
    hass.data[DOMAIN] = {entry.entry_id: coordinator}
    return hass, entry, coordinator


async def async_setup_platform(
    hass, entry, coordinator, setup_entry, domain: str | None = None
) -> dict[str, Any]:
    """Run a platform's async_setup_entry and return its entities by unique_id.

    With a domain, added entities are also put in the entity registry, as Home
    Assistant would do.
    """
    added: list[Any] = []

    def add_entities(entities):
        for entity in entities:
            coordinator.async_add_listener(entity._handle_coordinator_update)
            added.append(entity)
            if domain is not None:
                er.async_get(hass).add(domain, DOMAIN, entity._attr_unique_id)

    await setup_entry(hass, entry, add_entities)

    class _ById(dict):
        def refresh(self):
            self.clear()
            self.update({e._attr_unique_id: e for e in added})
            return self

    return _ById().refresh()
