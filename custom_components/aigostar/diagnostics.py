"""Diagnostics for Aigostar: what the cloud reports for each device.

The download is meant to be attached to a GitHub issue. It carries what is
needed to support a device the integration does not know yet (the TSL of each
product, the properties each device reports, the errors the cloud returns) and
redacts whatever identifies the account, a device or the home network.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .alibaba_api import AlibabaIoTError, TslUnavailableError
from .const import CONF_EMAIL, CONF_SESSION, DOMAIN
from .coordinator import (
    MAX_CONCURRENT_PROPERTY_POLLS,
    AigostarCoordinator,
    AigostarDeviceData,
)

REDACTED = "**REDACTED**"

# Account metadata (listBindingByAccount): keys, compared case-insensitively,
# that identify the account or a device. nickName is the name given in the
# AigoSmart app.
METADATA_REDACT_KEYS = frozenset({
    "email",
    "password",
    "iotid",
    "devicename",
    "nickname",
    "identityid",
    "identityalias",
    "sn",
    "ip",
    "localip",
    "deviceip",
})
# Parts that redact a metadata key wherever they appear in it. Used on the
# account metadata only: its keys are Alibaba's own field names.
METADATA_REDACT_PARTS = ("bssid", "ssid", "mac", "token", "secret", "password", "location")

# Device properties: identifiers that carry network or location data. An exact
# list, because parts of words would also hide properties such as MachineStatus.
PROPERTY_REDACT_KEYS = frozenset({
    "wifi_ap_bssid",
    "bssid",
    "ssid",
    "wifi_ssid",
    "wifi_ap_ssid",
    "mac",
    "macaddress",
    "mac_address",
    "ip",
    "ipaddress",
    "ip_address",
    "localip",
    "geolocation",
})

# Metadata values that identify the account or a device. They are also removed
# wherever else they appear: the TSL's "link" is /sys/<productKey>/<deviceName>/thing/.
IDENTIFIER_FIELDS = ("iotId", "deviceName", "identityId", "identityAlias")
# Fields of the session kept in the config entry that are secrets. The download
# never includes the entry's data; their values are removed wherever else they
# might appear, an error message included.
SESSION_SECRET_FIELDS = ("iotToken", "refreshToken", "identityId")
MIN_IDENTIFIER_LENGTH = 6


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


def scrub_identifiers(value: Any, identifiers: Collection[str]) -> Any:
    """Replace every occurrence of the given identifiers in the strings of value."""
    if isinstance(value, str):
        for identifier in identifiers:
            value = value.replace(identifier, REDACTED)
        return value
    if isinstance(value, dict):
        return {key: scrub_identifiers(item, identifiers) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_identifiers(item, identifiers) for item in value]
    return value


def _identifiers(devices: list[AigostarDeviceData], entry: ConfigEntry) -> list[str]:
    """Identifier values of the account, its session and its devices, longest first."""
    values = {str(entry.data.get(CONF_EMAIL) or "")}
    session = entry.data.get(CONF_SESSION)
    if isinstance(session, Mapping):
        values.update(str(session.get(field) or "") for field in SESSION_SECRET_FIELDS)
    for dev in devices:
        values.update(str(dev.raw_device.get(field) or "") for field in IDENTIFIER_FIELDS)
    found = [value for value in values if len(value) >= MIN_IDENTIFIER_LENGTH]
    # Longest first, so a value containing another one is replaced whole.
    return sorted(found, key=len, reverse=True)


def _describe_error(exc: Exception) -> dict[str, Any]:
    """The error code and message the cloud returned, or the local failure."""
    if isinstance(exc, TslUnavailableError):
        # Every apiVer was refused: keep each answer, keyed by apiVer.
        return {api_ver: _describe_error(err) for api_ver, err in exc.errors.items()}
    if isinstance(exc, AlibabaIoTError):
        result = exc.result if isinstance(exc.result, dict) else {}
        return {
            "code": exc.code,
            "message": result.get("message"),
            "localized_message": result.get("localizedMsg"),
        }
    return {"error": type(exc).__name__, "message": str(exc)}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return the account's devices, their properties and their products' TSL."""
    coordinator: AigostarCoordinator = hass.data[DOMAIN][entry.entry_id]
    devices = list((coordinator.data or {}).values())
    sem = asyncio.Semaphore(MAX_CONCURRENT_PROPERTY_POLLS)

    async def _read(fetch: Callable[[str], Awaitable[Any]], iot_id: str) -> tuple[Any, Any]:
        """(result, None) on success, (None, error description) on failure."""
        async with sem:
            try:
                return await fetch(iot_id), None
            except Exception as exc:
                return None, _describe_error(exc)

    # The TSL belongs to the product: read it once, through its first device.
    products: dict[str, AigostarDeviceData] = {}
    for dev in devices:
        products.setdefault(str(dev.raw_device.get("productKey") or "unknown"), dev)

    cloud_properties = await asyncio.gather(
        *(_read(coordinator.async_fetch_device_properties, dev.iot_id) for dev in devices)
    )
    tsls = await asyncio.gather(
        *(_read(coordinator.async_fetch_product_tsl, dev.iot_id) for dev in products.values())
    )

    product_entries: dict[str, Any] = {}
    for (product_key, dev), (answer, error) in zip(products.items(), tsls):
        product = {
            "productName": dev.raw_device.get("productName"),
            "categoryKey": dev.raw_device.get("categoryKey"),
        }
        if error is None:
            api_ver, tsl = answer
            product["tsl_api_ver"] = api_ver  # which apiVer of /thing/tsl/get answered
            product["tsl"] = tsl
        else:
            product["tsl_error"] = error
        product_entries[product_key] = product

    device_entries: list[dict[str, Any]] = []
    for dev, (props, error) in zip(devices, cloud_properties):
        device = {
            "metadata": redact_metadata(dev.raw_device),
            "online": dev.online,
            "device_type": dev.device_type,
            "type_confirmed": dev.type_confirmed,
            # What the last poll kept (online devices only), then a fresh read
            # that also returns the cached shadow of offline devices.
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
            # The account's region: which IoT gateway the integration talks to
            "iot_gateway": urlsplit(coordinator.api_base_url).hostname,
            "products": product_entries,
            "devices": device_entries,
        },
        _identifiers(devices, entry),
    )
