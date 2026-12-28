"""Diagnostics for Aigostar: what the cloud reports for each device.

The download is meant to be attached to a GitHub issue. It carries what is
needed to support a device the integration does not know yet (the TSL of each
product, the properties each device reports, the errors the cloud returns) and
redacts whatever identifies the account, a device or the home network.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Mapping
import re
from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .alibaba_api import AlibabaIoTError, TslUnavailableError
from .const import CONF_DEVICE_ID, CONF_EMAIL, CONF_SESSION
from .coordinator import (
    MAX_CONCURRENT_PROPERTY_POLLS,
    AigostarCoordinator,
    AigostarDeviceData,
    get_coordinator,
)

REDACTED = "**REDACTED**"

METADATA_REDACT_KEYS = frozenset({
    "email",
    "password",
    "phone",
    "mobile",
    "username",
    "userid",
    "account",
    "openid",
    "iotid",
    "devicename",
    "nickname",
    "identityid",
    "identityalias",
    "sn",
    "serialnumber",
    "serial_number",
    "ip",
    "ipaddress",
    "ip_address",
    "localip",
    "local_ip",
    "deviceip",
    "device_ip",
    "wanip",
    "wan_ip",
})
METADATA_REDACT_PARTS = (
    "bssid", "ssid", "mac", "token", "secret", "password", "location", "shareuser",
)

PROPERTY_REDACT_KEYS = frozenset({
    "wifi_ap_bssid",
    "wifi_bssid",
    "wifibssid",
    "ap_bssid",
    "bssid",
    "ssid",
    "wifi_ssid",
    "wifissid",
    "wifi_ap_ssid",
    "ap_ssid",
    "mac",
    "macaddress",
    "mac_address",
    "device_mac",
    "wifi_mac",
    "ble_mac",
    "bt_mac",
    "ip",
    "ipaddress",
    "ip_address",
    "localip",
    "local_ip",
    "deviceip",
    "device_ip",
    "wifi_ip",
    "wan_ip",
    "lan_ip",
    "sn",
    "serial_number",
    "device_sn",
    "imei",
    "iccid",
    "uuid",
    "geolocation",
    "latitude",
    "longitude",
    "gps",
})

IDENTIFIER_FIELDS = ("iotId", "deviceName", "nickName", "sn", "identityId", "identityAlias")
SESSION_SECRET_FIELDS = ("iotToken", "refreshToken", "identityId")
MIN_IDENTIFIER_LENGTH = 6
TSL_LINK_DEVICE_RE = re.compile(r"(/sys/[^/]+/)[^/]+(/thing/?)")


def _redact(value: Any, is_sensitive: Callable[[str], bool]) -> Any:
    """Return a copy of value with the value of every sensitive key redacted."""
    if isinstance(value, dict):
        return {
            key: REDACTED if is_sensitive(str(key).lower()) else _redact(item, is_sensitive)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, is_sensitive) for item in value]
    return value


def redact_metadata(value: Any) -> Any:
    """Redact account metadata: known keys, and keys containing a sensitive part."""
    return _redact(
        value,
        lambda key: key in METADATA_REDACT_KEYS
        or any(part in key for part in METADATA_REDACT_PARTS),
    )


def redact_properties(value: Any) -> Any:
    """Redact the network and location properties of a device, by exact identifier."""
    return _redact(value, lambda key: key in PROPERTY_REDACT_KEYS)


def redact_tsl(tsl: Any) -> Any:
    """Redact device-identifying profile fields and /sys/<pk>/<deviceName>/thing/ links in a TSL."""
    if not isinstance(tsl, dict):
        return tsl
    copied = dict(tsl)
    profile = copied.get("profile")
    if isinstance(profile, dict) and "deviceName" in profile:
        copied["profile"] = {**profile, "deviceName": REDACTED}
    link = copied.get("link")
    if isinstance(link, str):
        copied["link"] = TSL_LINK_DEVICE_RE.sub(rf"\1{REDACTED}\2", link)
    return copied


def _compile_scrub_pattern(identifiers: Collection[str]) -> re.Pattern[str] | None:
    ordered = sorted({item for item in identifiers if item}, key=len, reverse=True)
    if not ordered:
        return None
    return re.compile("|".join(re.escape(item) for item in ordered), re.IGNORECASE)


def scrub_identifiers(
    value: Any,
    identifiers: Collection[str],
    _pattern: re.Pattern[str] | None = None,
) -> Any:
    """Replace every occurrence of the given identifiers across strings and dict keys."""
    pattern = _pattern if _pattern is not None else _compile_scrub_pattern(identifiers)
    if pattern is None:
        return value
    if isinstance(value, str):
        if value == REDACTED:
            return value
        return pattern.sub(REDACTED, value)
    if isinstance(value, dict):
        return {
            (pattern.sub(REDACTED, key) if isinstance(key, str) and key != REDACTED else key):
            scrub_identifiers(item, identifiers, pattern)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [scrub_identifiers(item, identifiers, pattern) for item in value]
    return value


def _identifiers(
    devices: list[AigostarDeviceData],
    entry: ConfigEntry,
    coordinator: AigostarCoordinator | None = None,
) -> list[str]:
    """Identifier values of the account, its session and its devices, longest first."""
    values: set[str] = set()
    email = str(entry.data.get(CONF_EMAIL) or "").strip()
    if email:
        values.add(email)
    device_id = str(entry.data.get(CONF_DEVICE_ID) or "").strip()
    if device_id:
        values.add(device_id)
    session = entry.data.get(CONF_SESSION)
    if isinstance(session, Mapping):
        values.update(str(session.get(field) or "").strip() for field in SESSION_SECRET_FIELDS)
    if coordinator is not None:
        values.update(
            val for val in (coordinator.iot_token, coordinator.refresh_token) if val
        )
    for dev in devices:
        values.update(str(dev.raw_device.get(field) or "").strip() for field in IDENTIFIER_FIELDS)
    found = [value for value in values if len(value) >= MIN_IDENTIFIER_LENGTH]
    return sorted(found, key=len, reverse=True)


def _describe_error(exc: Exception) -> dict[str, Any]:
    """The error code and message the cloud returned, or the local failure."""
    if isinstance(exc, TslUnavailableError):
        return {api_ver: _describe_error(err) for api_ver, err in exc.errors.items()}
    if isinstance(exc, AlibabaIoTError):
        result = exc.result if isinstance(exc.result, dict) else {}
        desc: dict[str, Any] = {
            "code": exc.code,
            "message": result.get("message"),
            "localized_message": result.get("localizedMsg"),
        }
        if "errorCode" in result:
            desc["gateway_error_code"] = result["errorCode"]
        if "requestId" in result:
            desc["request_id"] = result["requestId"]
        return desc
    return {"error": type(exc).__name__, "message": str(exc)}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return the account's devices, their properties and their products' TSL."""
    coordinator = get_coordinator(hass, entry)
    devices = list((coordinator.data or {}).values())
    sem = asyncio.Semaphore(MAX_CONCURRENT_PROPERTY_POLLS)

    async def _read(coro_factory: Callable[[], Awaitable[Any]]) -> tuple[Any, Any]:
        async with sem:
            try:
                return await coro_factory(), None
            except Exception as exc:
                return None, _describe_error(exc)

    products: dict[str, AigostarDeviceData] = {}
    for dev in devices:
        products.setdefault(str(dev.raw_device.get("productKey") or "unknown"), dev)

    # Run property reads and product TSL reads concurrently in one gather pipeline
    prop_coros = [
        _read(lambda iot_id=dev.iot_id: coordinator.async_fetch_device_properties(iot_id))
        for dev in devices
    ]
    tsl_coros = [
        _read(
            lambda iot_id=dev.iot_id, pk=product_key: coordinator.async_fetch_product_tsl(
                iot_id, pk if pk != "unknown" else None
            )
        )
        for product_key, dev in products.items()
    ]
    combined = await asyncio.gather(*prop_coros, *tsl_coros)
    cloud_properties = combined[: len(devices)]
    tsls = combined[len(devices) :]

    product_entries: dict[str, Any] = {}
    for (product_key, dev), (answer, error) in zip(products.items(), tsls):
        product: dict[str, Any] = {
            "productName": dev.raw_device.get("productName"),
            "categoryKey": dev.raw_device.get("categoryKey"),
        }
        if error is None:
            api_ver, tsl = answer
            product["tsl_api_ver"] = api_ver
            product["tsl"] = redact_tsl(tsl)
        else:
            product["tsl_error"] = error
        product_entries[product_key] = product

    device_entries: list[dict[str, Any]] = []
    for dev, (props, error) in zip(devices, cloud_properties):
        device: dict[str, Any] = {
            "metadata": redact_metadata(dev.raw_device),
            "online": dev.online,
            "device_type": dev.device_type,
            "type_confirmed": dev.type_confirmed,
            "polled_properties": redact_properties(dev.properties),
        }
        if error is None:
            device["cloud_properties"] = redact_properties(props)
        else:
            device["cloud_properties_error"] = error
        device_entries.append(device)

    return scrub_identifiers(
        {
            "last_update_success": getattr(coordinator, "last_update_success", None),
            "iot_gateway": urlsplit(coordinator.api_base_url).hostname,
            "session_health": {
                "token_expires_in_s": coordinator.token_expires_in_seconds,
                "in_refresh_cooldown": coordinator._in_refresh_cooldown(),
                "region_fallback": coordinator.region_fallback,
            },
            "products": product_entries,
            "devices": device_entries,
        },
        _identifiers(devices, entry, coordinator),
    )
