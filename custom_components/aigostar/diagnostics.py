"""Diagnostics for Aigostar: what the cloud reports for each device.

The download is meant to be attached to a GitHub issue. It carries what is
needed to support a device the integration does not know yet (the TSL of each
product, the properties each device reports, the errors the cloud returns) and
redacts whatever identifies the account, a device or the home network.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .alibaba_api import AlibabaIoTError
from .const import DOMAIN
from .coordinator import (
    MAX_CONCURRENT_PROPERTY_POLLS,
    AigostarCoordinator,
    AigostarDeviceData,
)

REDACTED = "**REDACTED**"

# Keys, compared case-insensitively, whose values identify the account, a
# device or the home network. nickName is the name given in the AigoSmart app.
REDACT_KEYS = frozenset({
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
# Parts that redact a key wherever they appear in it: the WIFI_AP_BSSID
# property, a MAC address field, any token, secret or location.
REDACT_KEY_PARTS = ("bssid", "ssid", "mac", "token", "secret", "password", "location")


def redact(value: Any) -> Any:
    """Return a copy of value with every sensitive key's value redacted."""
    if isinstance(value, dict):
        return {
            key: REDACTED if _is_sensitive(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def _is_sensitive(key: Any) -> bool:
    text = str(key).lower()
    return text in REDACT_KEYS or any(part in text for part in REDACT_KEY_PARTS)


def _describe_error(exc: Exception) -> dict[str, Any]:
    """The error code and message the cloud returned, or the local failure."""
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

    async def _read(
        fetch: Callable[[str], Awaitable[Any]], iot_id: str, name: str
    ) -> dict[str, Any]:
        async with sem:
            try:
                return {name: redact(await fetch(iot_id))}
            except Exception as exc:
                return {f"{name}_error": _describe_error(exc)}

    # The TSL belongs to the product: read it once, through its first device.
    products: dict[str, AigostarDeviceData] = {}
    for dev in devices:
        products.setdefault(str(dev.raw_device.get("productKey") or "unknown"), dev)

    cloud_properties = await asyncio.gather(
        *(
            _read(coordinator.async_fetch_device_properties, dev.iot_id, "cloud_properties")
            for dev in devices
        )
    )
    tsls = await asyncio.gather(
        *(
            _read(coordinator.async_fetch_product_tsl, dev.iot_id, "tsl")
            for dev in products.values()
        )
    )

    return {
        "last_update_success": getattr(coordinator, "last_update_success", None),
        "products": {
            product_key: {
                "productName": dev.raw_device.get("productName"),
                "categoryKey": dev.raw_device.get("categoryKey"),
                **tsl,
            }
            for (product_key, dev), tsl in zip(products.items(), tsls)
        },
        "devices": [
            {
                "metadata": redact(dev.raw_device),
                "online": dev.online,
                "device_type": dev.device_type,
                "type_confirmed": dev.type_confirmed,
                # What the last poll kept (online devices only), then a fresh
                # read that also returns the cached shadow of offline devices.
                "polled_properties": redact(dev.properties),
                **props,
            }
            for dev, props in zip(devices, cloud_properties)
        ],
    }
