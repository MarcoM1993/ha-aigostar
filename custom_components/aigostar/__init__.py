"""Aigostar integration for Home Assistant — automatic login & cloud coordinator."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady

from .alibaba_api import NeedSecurityCodeError, full_login_sync
from .const import APP_KEY, APP_SECRET, CONF_EMAIL, CONF_PASSWORD, DOMAIN
from .coordinator import AigostarCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["light"]
SERVICE_SYNC = "sync_devices"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = dict(entry.data)
    email = data[CONF_EMAIL]
    password = data[CONF_PASSWORD]

    try:
        session = await hass.async_add_executor_job(
            full_login_sync,
            email,
            password,
            APP_KEY,
            APP_SECRET,
        )
    except NeedSecurityCodeError as exc:
        _LOGGER.error(
            "Aigostar login requires email security verification for %s: %s",
            email,
            exc,
        )
        return False
    except Exception as exc:
        raise ConfigEntryNotReady(f"Failed to authenticate with Aigostar cloud: {exc}") from exc

    coordinator = AigostarCoordinator(
        hass,
        entry,
        email=email,
        password=password,
        app_key=APP_KEY,
        app_secret=APP_SECRET,
        session=session,
    )
    await coordinator.async_config_entry_first_refresh()

    devices = coordinator.data or {}
    online_count = sum(1 for d in devices.values() if d.online)
    _LOGGER.info(
        "Aigostar: login OK, %d devices discovered (%d online)",
        len(devices),
        online_count,
    )

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    async def _handle_sync_service(call: ServiceCall) -> None:
        for eid in list(hass.data.get(DOMAIN, {})):
            cfg_entry = hass.config_entries.async_get_entry(eid)
            if cfg_entry:
                _LOGGER.info("Aigostar sync_devices: reloading integration %s", cfg_entry.title)
                await hass.config_entries.async_reload(eid)

    if not hass.services.has_service(DOMAIN, SERVICE_SYNC):
        hass.services.async_register(DOMAIN, SERVICE_SYNC, _handle_sync_service)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data.get(DOMAIN):
            hass.services.async_remove(DOMAIN, SERVICE_SYNC)
    return unload_ok
