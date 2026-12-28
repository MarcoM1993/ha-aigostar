"""A fake async Aigostar / Alibaba Cloud IoT client for platform & coordinator tests."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from typing import Any
from unittest.mock import patch

from tests.ha_stubs import install_ha_stubs

install_ha_stubs()

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402

from custom_components.aigostar.alibaba_api import (  # noqa: E402
    LEGACY_DEVICE_ID,
    AlibabaIoTError,
)
from custom_components.aigostar.const import DOMAIN  # noqa: E402
from custom_components.aigostar.coordinator import AigostarCoordinator  # noqa: E402

COORDINATOR = "custom_components.aigostar.coordinator"
SETUP = "custom_components.aigostar"
FLOW = "custom_components.aigostar.config_flow"


class FakeCloud:
    """Async fake of AigostarCloud holding devices, TSL shadows, and a log of commands."""

    _current: FakeCloud | None = None

    def __init__(self, devices: list[dict[str, Any]], props: dict[str, dict[str, Any]]):
        self.devices = devices
        self.props = props
        self.device_id = LEGACY_DEVICE_ID
        self.closed = False
        self.yield_on_io = False
        self.before_call_hook: Any = None

        self.set_calls: list[tuple[str, dict[str, Any]]] = []
        self.set_errors: dict[str, Exception] = {}
        self.get_errors: dict[str, Exception] = {}

        self.tsl: dict[str, Any] = {}
        self.tsl_api_ver = "1.0.2"
        self.tsl_errors: dict[str, Exception] = {}
        self.tsl_calls: list[str] = []

        self.valid_tokens: set[str] | None = None
        self.refresh_error: Exception | None = None
        self.login_error: Exception | None = None
        self.send_code_error: Exception | None = None
        self.send_code_calls: list[str] = []
        self.refresh_calls: list[tuple[str, str]] = []
        self.login_calls = 0
        self.login_args: list[tuple[str, str, str]] = []
        self.refresh_leaves_out: set[str] = set()
        self.refreshed_tokens_work = True
        self.login_tokens_work = True
        self.login_identity_id = "identity-1"
        self.login_api_base_url: str | None = None

        self.base_urls: list[str | None] = []
        self._stack: ExitStack | None = None
        self._prev_current: FakeCloud | None = None

    async def _maybe_yield(self, op: str, *args: Any) -> None:
        if self.yield_on_io:
            await asyncio.sleep(0)
        if self.before_call_hook is not None:
            await self.before_call_hook(op, args)

    def _new_session(
        self, iot_token: str, refresh_token: str, accepted: bool = True
    ) -> dict[str, Any]:
        if accepted and self.valid_tokens is not None:
            self.valid_tokens.add(iot_token)
        session: dict[str, Any] = {
            "iotToken": iot_token,
            "iotTokenExpire": 72000,
            "refreshToken": refresh_token,
            "refreshTokenExpire": 720000,
            "identityId": self.login_identity_id,
        }
        if self.login_api_base_url is not None:
            session["apiBaseUrl"] = self.login_api_base_url
        return session

    async def async_close(self) -> None:
        self.closed = True

    async def refresh_session(
        self, refresh_token: str, identity_id: str, *, base_url: str | None = None
    ) -> dict[str, Any]:
        await self._maybe_yield("refresh_session", refresh_token, identity_id, base_url)
        self.refresh_calls.append((refresh_token, identity_id))
        self.base_urls.append(base_url)
        if self.refresh_error is not None:
            raise self.refresh_error
        n = len(self.refresh_calls)
        session = self._new_session(
            f"refreshed-token-{n}", f"refreshed-refresh-{n}", self.refreshed_tokens_work
        )
        session.pop("apiBaseUrl", None)  # real refresh answers carry no apiBaseUrl
        return {k: v for k, v in session.items() if k not in self.refresh_leaves_out}

    async def login(self, email: str, password: str, security_code: str = "") -> dict[str, Any]:
        await self._maybe_yield("login", email, password, security_code)
        self.login_calls += 1
        self.login_args.append((email, password, security_code))
        if self.login_error is not None:
            raise self.login_error
        n = self.login_calls
        return self._new_session(f"login-token-{n}", f"login-refresh-{n}", self.login_tokens_work)

    async def send_verification_code(self, email: str) -> dict[str, Any]:
        await self._maybe_yield("send_verification_code", email)
        self.send_code_calls.append(email)
        if self.send_code_error is not None:
            raise self.send_code_error
        return {"ok": True}

    async def list_devices(
        self, iot_token: str, *, base_url: str | None = None
    ) -> list[dict[str, Any]]:
        await self._maybe_yield("list_devices", iot_token, base_url)
        self.base_urls.append(base_url)
        if self.valid_tokens is not None and iot_token not in self.valid_tokens:
            raise AlibabaIoTError(401, {"code": 401, "message": "request auth error."})
        return [dict(dev) for dev in self.devices]

    async def get_properties(
        self, iot_id: str, iot_token: str, *, base_url: str | None = None
    ) -> dict[str, Any]:
        await self._maybe_yield("get_properties", iot_id, iot_token, base_url)
        self.base_urls.append(base_url)
        if iot_id in self.get_errors:
            raise self.get_errors[iot_id]
        return dict(self.props.get(iot_id, {}))

    async def get_tsl(
        self, iot_id: str, iot_token: str, *, base_url: str | None = None
    ) -> tuple[str, Any]:
        await self._maybe_yield("get_tsl", iot_id, iot_token, base_url)
        self.base_urls.append(base_url)
        self.tsl_calls.append(iot_id)
        product_key = next(
            (dev.get("productKey") for dev in self.devices if dev.get("iotId") == iot_id),
            None,
        )
        if product_key in self.tsl_errors:
            raise self.tsl_errors[product_key]
        return self.tsl_api_ver, self.tsl.get(product_key)

    async def set_properties(
        self, iot_id: str, items: dict[str, Any], iot_token: str, *, base_url: str | None = None
    ) -> None:
        await self._maybe_yield("set_properties", iot_id, items, iot_token, base_url)
        self.base_urls.append(base_url)
        if iot_id in self.set_errors:
            raise self.set_errors[iot_id]
        self.set_calls.append((iot_id, dict(items)))

    def _make_for_setup(self, hass: Any, device_id: str = LEGACY_DEVICE_ID) -> FakeCloud:
        self.device_id = device_id
        self.closed = False
        return self

    def _make_for_flow(self_flow: Any, cloud_self: FakeCloud) -> FakeCloud:
        cloud_self.device_id = getattr(self_flow, "_device_id", "") or LEGACY_DEVICE_ID
        cloud_self.closed = False
        return cloud_self

    def __enter__(self) -> FakeCloud:
        self._prev_current = FakeCloud._current
        FakeCloud._current = self
        self._stack = ExitStack()
        self._stack.enter_context(
            patch(f"{SETUP}._create_cloud_client", side_effect=self._make_for_setup)
        )
        cloud_ref = self
        self._stack.enter_context(
            patch(
                f"{FLOW}.AigostarConfigFlow._new_cloud_client",
                autospec=True,
                side_effect=lambda flow_self: cloud_ref._make_for_flow.__func__(flow_self, cloud_ref),
            )
        )
        return self

    def __exit__(self, *exc_info) -> None:
        FakeCloud._current = self._prev_current
        assert self._stack is not None
        self._stack.close()


async def async_setup_coordinator(
    hass: HomeAssistant | None = None,
    cloud: FakeCloud | None = None,
    session: dict[str, Any] | None = None,
) -> tuple[HomeAssistant, ConfigEntry, AigostarCoordinator]:
    """Create a coordinator for the fake account and run its first refresh."""
    hass = hass or HomeAssistant()
    active_cloud = cloud or FakeCloud._current
    assert active_cloud is not None, "Enter a FakeCloud context or pass cloud= explicitly"
    entry = ConfigEntry(entry_id="test_entry")
    hass.config_entries.async_add(entry)
    coordinator = AigostarCoordinator(
        hass,
        entry,
        cloud=active_cloud,
        session=session or {"iotToken": "tok", "refreshToken": "r", "identityId": "i"},
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    hass.data[DOMAIN] = {entry.entry_id: coordinator}
    return hass, entry, coordinator


async def async_setup_platform(
    hass, entry, coordinator, setup_entry, domain: str | None = None
) -> dict[str, Any]:
    """Run a platform's async_setup_entry and return its entities by unique_id."""
    added: list[Any] = []

    def add_entities(entities):
        for entity in entities:
            coordinator.async_add_listener(entity._handle_coordinator_update)
            added.append(entity)
            info = getattr(entity, "_attr_device_info", None)
            if isinstance(info, dict) and info.get("identifiers"):
                dr.async_get(hass).async_get_or_create(
                    config_entry_id=entry.entry_id,
                    identifiers=info["identifiers"],
                    name=info.get("name"),
                    manufacturer=info.get("manufacturer"),
                    model=info.get("model"),
                    sw_version=info.get("sw_version"),
                )
            if domain is not None:
                er.async_get(hass).add(domain, DOMAIN, entity._attr_unique_id)

    await setup_entry(hass, entry, add_entities)

    class _ById(dict):
        def refresh(self):
            self.clear()
            self.update({e._attr_unique_id: e for e in added})
            return self

    return _ById().refresh()
