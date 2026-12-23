"""Device classification and defensive parsing of Alibaba Cloud IoT TSL values."""
from __future__ import annotations

import json
import math
from typing import Any

from .const import (
    CATEGORY_AIR_FRYER,
    CATEGORY_FAN,
    DEVICE_TYPE_AIR_FRYER,
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_GATEWAY,
    DEVICE_TYPE_KETTLE,
    DEVICE_TYPE_LIGHT,
    KETTLE_NAME_HINTS,
    NODE_TYPE_GATEWAY,
    PROP_BRIGHTNESS_LC,
    PROP_COLOR_TEMP_LC,
    PROP_FAN_POWER,
    PROP_FAN_SPEED,
    PROP_FRYER_POWER,
    PROP_FRYER_PROGRAM,
    PROP_FRYER_TEMP,
    PROP_FRYER_TIME,
    PROP_KETTLE_HEATING,
    PROP_KETTLE_TARGET,
    PROP_SWITCH,
    PROP_SWITCH_LC,
)

# Property sets that identify a device type. A bulb reports LightSwitch; the
# fan, kettle and air fryer TSLs have no LightSwitch. The air fryer's
# properties are single letters, so it takes four of them together: power,
# program, temperature and cook time. A light with lower-camelCase
# identifiers (Bluetooth Mesh, some Wi-Fi bulbs) reports powerstate, brightness
# and colorTemperature instead. powerstate is the fan's switch too, and
# powerstate with brightness could be a fan with a display-brightness setting,
# so colorTemperature is required as well: every lower-camelCase light seen so
# far reports it. A dimmable-only one stays a light through the metadata, just
# unconfirmed.
FAN_SIGNATURE = frozenset({PROP_FAN_POWER, PROP_FAN_SPEED})
KETTLE_SIGNATURE = frozenset({PROP_KETTLE_HEATING, PROP_KETTLE_TARGET})
AIR_FRYER_SIGNATURE = frozenset(
    {PROP_FRYER_POWER, PROP_FRYER_PROGRAM, PROP_FRYER_TEMP, PROP_FRYER_TIME}
)
LIGHT_LC_SIGNATURE = frozenset({PROP_SWITCH_LC, PROP_BRIGHTNESS_LC, PROP_COLOR_TEMP_LC})


def device_type_from_properties(properties: dict[str, Any]) -> str | None:
    """Return the device type the TSL properties prove, or None.

    LightSwitch wins, so a device that works as a light today keeps its light.
    A lower-camelCase light (powerstate, brightness and colorTemperature) comes
    after the fan, the kettle and the air fryer, so a device of those types that
    also reports them keeps its type.
    """
    keys = set(properties or ())
    if PROP_SWITCH in keys:
        return DEVICE_TYPE_LIGHT
    if FAN_SIGNATURE <= keys:
        return DEVICE_TYPE_FAN
    if KETTLE_SIGNATURE <= keys:
        return DEVICE_TYPE_KETTLE
    if AIR_FRYER_SIGNATURE <= keys:
        return DEVICE_TYPE_AIR_FRYER
    if LIGHT_LC_SIGNATURE <= keys:
        return DEVICE_TYPE_LIGHT
    return None


def device_type_from_metadata(raw_device: dict[str, Any]) -> str:
    """Best guess from the account metadata, for a device that never reported.

    productName is localized by the cloud (it can be French or Chinese), so
    categoryKey is preferred. Anything unrecognized stays a light, which is what
    every device was before other device types were supported.
    """
    category = str(raw_device.get("categoryKey") or "").strip().lower()
    product = str(raw_device.get("productName") or "").strip().lower()
    if category == CATEGORY_FAN:
        return DEVICE_TYPE_FAN
    if category == CATEGORY_AIR_FRYER:
        return DEVICE_TYPE_AIR_FRYER
    if "kettle" in category or any(hint in product for hint in KETTLE_NAME_HINTS):
        return DEVICE_TYPE_KETTLE
    return DEVICE_TYPE_LIGHT


def is_gateway(raw_device: dict[str, Any]) -> bool:
    """True when the account metadata marks the device as a gateway.

    That is nodeType "GATEWAY" (any case) or isEdgeGateway true. A mesh
    gateway such as the "Smart Mesh Gw" only relays its sub-devices.
    """
    node_type = str(raw_device.get("nodeType") or "").strip().upper()
    return node_type == NODE_TYPE_GATEWAY or to_bool(raw_device.get("isEdgeGateway")) is True


def resolve_device_type(
    previous: tuple[str, bool] | None,
    registered: str | None,
    raw_device: dict[str, Any],
    properties: dict[str, Any],
) -> tuple[str, bool]:
    """Return (device type, confirmed by properties) for one poll.

    In order: what the properties prove; what this device already was in this
    session (a poll without properties must not change it); gateway metadata;
    the type of the entity it already has in the entity registry (a fan,
    kettle or air fryer offline at a restart stays one); the account metadata.
    Only a type proved by properties is "confirmed", and only a confirmed type
    may delete another entity.

    A gateway gets no entities unless its properties prove a type. Its check
    comes before the registry because earlier versions registered a light for
    every device, gateways included; that light is not deleted (the gateway
    type is not confirmed), it is just no longer provided.
    """
    proven = device_type_from_properties(properties)
    if proven is not None:
        return proven, True
    if previous is not None:
        return previous
    if is_gateway(raw_device):
        return DEVICE_TYPE_GATEWAY, False
    if registered is not None:
        return registered, False
    return device_type_from_metadata(raw_device), False


def device_name(raw_device: dict[str, Any], iot_id: str) -> str:
    """User-facing device name as set in the AigoSmart app."""
    name = raw_device.get("nickName") or raw_device.get("deviceName") or iot_id[:12]
    return str(name).strip()


# ----------------------------------------------------------------------
# Defensive parsing: cloud values may be strings, None or garbage
# ----------------------------------------------------------------------


def to_number(value: Any) -> float | None:
    """Return a finite float, or None when the value is not a usable number."""
    if isinstance(value, bool):
        return float(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def to_int(value: Any) -> int | None:
    """Return the value rounded to an int, or None."""
    number = to_number(value)
    return None if number is None else int(round(number))


def to_bool(value: Any) -> bool | None:
    """Return a bool for 0/1, "0"/"1", true/false and on/off; None otherwise."""
    if isinstance(value, bool):
        return value
    number = to_number(value)
    if number is not None:
        return number != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "on"):
            return True
        if text in ("false", "off"):
            return False
    return None


def to_struct(value: Any) -> dict[str, Any] | None:
    """Return a struct property, which may arrive as a dict or a JSON string."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            return None
        if isinstance(decoded, dict):
            return decoded
    return None
