"""
Switch platform for Aigostar — Kettle support.
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .alibaba_api import AlibabaIoTClient
from .const import (
    DOMAIN,
    PROP_KETTLE_KEEP_WARM,
    PROP_KETTLE_SWITCH,
)

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Aigostar switch platform."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    devices = entry_data["devices"]
    iot_token = entry_data["iot_token"]
    app_key = entry_data["app_key"]
    app_secret = entry_data["app_secret"]

    entities = []
    for dev in devices:
        product_name = (dev.get("productName") or "").lower()
        if "kettle" in product_name or "bouilloire" in product_name:
            iot_id = dev.get("iotId", "")
            client = AlibabaIoTClient(iot_id, iot_token, app_key, app_secret)
            nick = dev.get("nickName") or dev.get("deviceName") or iot_id[:12]
            status = dev.get("status", 0)

            # Boiling Switch
            entities.append(AigostarKettleSwitch(client, iot_id, nick, online=(status == 1), raw_device=dev))
            # Keep Warm Switch
            entities.append(AigostarKettleKeepWarmSwitch(client, iot_id, nick, online=(status == 1), raw_device=dev))

    if entities:
        # Register entities for token refresh
        hass.data.setdefault(f"{DOMAIN}_entities", {})
        hass.data[f"{DOMAIN}_entities"].setdefault("switch", {})
        hass.data[f"{DOMAIN}_entities"]["switch"][entry.entry_id] = entities
        
        async_add_entities(entities, update_before_add=True)

class AigostarKettleSwitch(SwitchEntity):
    """Aigostar kettle boiling switch."""

    _attr_has_entity_name = True
    _attr_name = "Boiling"
    _attr_icon = "mdi:kettle-steam"

    def __init__(self, client: AlibabaIoTClient, iot_id: str, name: str, online: bool, raw_device: dict) -> None:
        """Initialize the switch."""
        self._client = client
        self._attr_unique_id = f"{iot_id}_heat_switch"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, iot_id)},
            name=name,
            manufacturer="Aigostar",
            model=raw_device.get("productName", "Electric Kettle"),
        )
        self._is_on = False
        self._available = online

    def update_token(self, new_token: str) -> None:
        """Update the iotToken after a refresh."""
        self._client.iot_token = new_token

    @property
    def is_on(self) -> bool:
        """Return True if entity is on."""
        return self._is_on

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._available

    def update(self) -> None:
        """Update the entity state."""
        try:
            props = self._client.get_properties_sync()
            self._is_on = bool(props.get(PROP_KETTLE_SWITCH))
            self._available = True
        except Exception:
            self._available = False

    def turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        try:
            self._client.set_properties_sync({PROP_KETTLE_SWITCH: 1})
            self._is_on = True
        except Exception as exc:
            _LOGGER.error("Aigostar Kettle [%s] turn_on failed: %s", self._attr_unique_id, exc)

    def turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        try:
            self._client.set_properties_sync({PROP_KETTLE_SWITCH: 0})
            self._is_on = False
        except Exception as exc:
            _LOGGER.error("Aigostar Kettle [%s] turn_off failed: %s", self._attr_unique_id, exc)


class AigostarKettleKeepWarmSwitch(SwitchEntity):
    """Aigostar kettle keep warm switch."""

    _attr_has_entity_name = True
    _attr_name = "Keep Warm"
    _attr_icon = "mdi:thermometer-plus"

    def __init__(self, client: AlibabaIoTClient, iot_id: str, name: str, online: bool, raw_device: dict) -> None:
        """Initialize the switch."""
        self._client = client
        self._attr_unique_id = f"{iot_id}_keepwarm_switch"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, iot_id)},
            name=name,
            manufacturer="Aigostar",
            model=raw_device.get("productName", "Electric Kettle"),
        )
        self._is_on = False
        self._available = online

    def update_token(self, new_token: str) -> None:
        """Update the iotToken after a refresh."""
        self._client.iot_token = new_token

    @property
    def is_on(self) -> bool:
        """Return True if entity is on."""
        return self._is_on

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._available

    def update(self) -> None:
        """Update the entity state."""
        try:
            props = self._client.get_properties_sync()
            self._is_on = bool(props.get(PROP_KETTLE_KEEP_WARM))
            self._available = True
        except Exception:
            self._available = False

    def turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        try:
            self._client.set_properties_sync({PROP_KETTLE_KEEP_WARM: 1})
            self._is_on = True
        except Exception as exc:
            _LOGGER.error("Aigostar Kettle [%s] keep_warm on failed: %s", self._attr_unique_id, exc)

    def turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        try:
            self._client.set_properties_sync({PROP_KETTLE_KEEP_WARM: 0})
            self._is_on = False
        except Exception as exc:
            _LOGGER.error("Aigostar Kettle [%s] keep_warm off failed: %s", self._attr_unique_id, exc)
