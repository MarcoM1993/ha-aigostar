"""Aigostar integration for Home Assistant — multi-account async cloud coordinator."""
from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.typing import ConfigType

from .alibaba_api import LEGACY_DEVICE_ID, AigostarCloud
from .const import (
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SESSION,
    DOMAIN,
    LEGACY_UNIQUE_ID,
)
from .coordinator import AigostarCoordinator, account_unique_id, stored_session

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["light", "fan", "number", "select", "sensor", "switch", "water_heater"]
SERVICE_SYNC = "sync_devices"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
SERVICE_SYNC_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): str,
    }
)


def _register_sync_service(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_SYNC):
        return

    async def _handle_sync_service(call: ServiceCall) -> None:
        target_id = call.data.get(ATTR_CONFIG_ENTRY_ID) if hasattr(call, "data") and call.data else None
        coordinators: dict[str, AigostarCoordinator] = hass.data.get(DOMAIN, {})
        for eid, coord in list(coordinators.items()):
            if target_id is not None and eid != target_id:
                continue
            _LOGGER.info("Aigostar sync_devices: requesting refresh for entry %s", eid[:8])
            await coord.async_request_refresh()

    hass.services.async_register(
        DOMAIN, SERVICE_SYNC, _handle_sync_service, schema=SERVICE_SYNC_SCHEMA
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register domain-level actions once at integration load."""
    hass.data.setdefault(DOMAIN, {})
    _register_sync_service(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate older ConfigEntries to VERSION 6 (multi-account + password removal)."""
    if entry.version > 6:
        _LOGGER.error(
            "Cannot downgrade Aigostar config entry %s from version %s",
            entry.entry_id,
            entry.version,
        )
        return False

    if entry.version < 6:
        _LOGGER.info(
            "Migrating Aigostar config entry %s from version %s to 6",
            entry.entry_id,
            entry.version,
        )
        new_data: dict[str, Any] = dict(entry.data)
        # Drop stored plaintext password: v6+ uses refreshToken + UI reauth
        new_data.pop(CONF_PASSWORD, None)

        email = str(new_data.get(CONF_EMAIL) or "").strip()
        if email:
            new_data[CONF_EMAIL] = email
        # Preserve legacy cuid so existing installations keep their UC device trust
        new_data.setdefault(CONF_DEVICE_ID, LEGACY_DEVICE_ID)

        session = new_data.get(CONF_SESSION)
        identity_id = session.get("identityId") if isinstance(session, Mapping) else None
        new_unique_id = entry.unique_id
        if new_unique_id in (None, "", LEGACY_UNIQUE_ID):
            candidate = account_unique_id(identity_id, email)
            if candidate:
                new_unique_id = candidate

        update_kwargs: dict[str, Any] = {"data": new_data, "version": 6}
        if new_unique_id != entry.unique_id:
            update_kwargs["unique_id"] = new_unique_id
        hass.config_entries.async_update_entry(entry, **update_kwargs)

    return True


def _create_cloud_client(hass: HomeAssistant, device_id: str) -> AigostarCloud:
    http_session = async_create_clientsession(
        hass, cookie_jar=aiohttp.DummyCookieJar()
    )
    return AigostarCloud(http_session, device_id=device_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one Aigostar account from a ConfigEntry."""
    hass.data.setdefault(DOMAIN, {})
    _register_sync_service(hass)

    session = stored_session(entry.data)
    if session is None:
        raise ConfigEntryAuthFailed(
            "No valid Aigostar session stored; please re-authenticate"
        )

    device_id = str(entry.data.get(CONF_DEVICE_ID) or LEGACY_DEVICE_ID)
    cloud = _create_cloud_client(hass, device_id)
    coordinator = AigostarCoordinator(
        hass,
        entry,
        cloud=cloud,
        session=session,
    )

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await coordinator.async_shutdown()
        await cloud.async_close()
        raise

    devices = coordinator.data or {}
    online_count = sum(1 for d in devices.values() if d.online)
    _LOGGER.info(
        "Aigostar [%s]: session OK, %d devices discovered (%d online)",
        entry.entry_id[:8],
        len(devices),
        online_count,
    )

    entry.runtime_data = coordinator
    hass.data[DOMAIN][entry.entry_id] = coordinator

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        entry.runtime_data = None
        await coordinator.async_shutdown()
        await cloud.async_close()
        raise

    entry.async_on_unload(cloud.async_close)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an Aigostar ConfigEntry and shut down its coordinator."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: AigostarCoordinator | None = hass.data.get(DOMAIN, {}).pop(
            entry.entry_id, None
        ) or getattr(entry, "runtime_data", None)
        entry.runtime_data = None
        if coordinator is not None:
            await coordinator.async_shutdown()
    return unload_ok
