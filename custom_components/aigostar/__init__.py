"""Aigostar integration for Home Assistant — automatic login & cloud coordinator."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .alibaba_api import AigostarAuthError, NeedSecurityCodeError, full_login_sync
from .const import APP_KEY, APP_SECRET, CONF_EMAIL, CONF_PASSWORD, DOMAIN
from .coordinator import AigostarCoordinator, stored_session

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["light", "fan", "number", "select", "sensor", "switch", "water_heater"]
SERVICE_SYNC = "sync_devices"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = dict(entry.data)
    email = data[CONF_EMAIL]
    password = data[CONF_PASSWORD]

    # Reuse the session of the last run: a full login at every start can make
    # the cloud ask for an email verification code. If the cloud refuses the
    # stored token, the coordinator renews it (refresh token, then full login).
    session = stored_session(data)
    if session is not None:
        _LOGGER.debug("Aigostar: reusing the stored session")
    else:
        try:
            session = await hass.async_add_executor_job(
                full_login_sync,
                email,
                password,
                APP_KEY,
                APP_SECRET,
            )
        except (NeedSecurityCodeError, AigostarAuthError) as exc:
            raise ConfigEntryAuthFailed(
                f"Aigostar authentication failed for {email}: {exc}"
            ) from exc
        except Exception as exc:
            raise ConfigEntryNotReady(
                f"Failed to connect to Aigostar cloud: {exc}"
            ) from exc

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
        "Aigostar: session OK, %d devices discovered (%d online)",
        len(devices),
        online_count,
    )

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    async def _handle_sync_service(call: ServiceCall) -> None:
        for eid, coord in list(hass.data.get(DOMAIN, {}).items()):
            _LOGGER.info("Aigostar sync_devices: refreshing devices for entry %s", eid)
            await coord.async_refresh()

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
