"""DataUpdateCoordinator for Aigostar smart devices."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
import functools
import inspect
import logging
import time
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .alibaba_api import (
    BASE_URL,
    AigostarAuthError,
    AlibabaIoTError,
    NeedSecurityCodeError,
    full_login_sync,
    get_device_properties_sync,
    get_thing_tsl_sync,
    list_devices_sync,
    refresh_iot_token_sync,
    set_device_properties_sync,
)
from .const import (
    CONF_SESSION,
    DEVICE_STATUS_ONLINE,
    DEVICE_TYPE_AIR_FRYER,
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_GATEWAY,
    DEVICE_TYPE_KETTLE,
    DEVICE_TYPE_LIGHT,
    DOMAIN,
    FRYER_COOKING_SUFFIX,
    IOT_ERR_DEVICE_OFFLINE,
    IOT_ERR_REQUEST_REQUIRED,
    IOT_ERR_UNAUTHORIZED,
    SCAN_INTERVAL_SECONDS,
    SESSION_FROM_CONFIG_FLOW,
    SESSION_ISSUED_AT,
    SESSION_REGION_FALLBACK,
    STORED_SESSION_KEYS,
)
from .devices import resolve_device_type

_LOGGER = logging.getLogger(__name__)

T = TypeVar("T")

AUTH_ERROR_CODES = {IOT_ERR_UNAUTHORIZED, IOT_ERR_REQUEST_REQUIRED}
MAX_CONCURRENT_PROPERTY_POLLS = 4
TOKEN_REFRESH_MARGIN_SECONDS = 1800
TOKEN_REFRESH_FAILURE_COOLDOWN_SECONDS = 180.0


def session_to_store(session: Mapping[str, Any], issued_at: float) -> dict[str, Any]:
    """What the config entry keeps of a cloud session: its STORED_SESSION_KEYS and when it was issued."""
    stored = {key: session[key] for key in STORED_SESSION_KEYS if key in session}
    stored[SESSION_ISSUED_AT] = issued_at
    return stored


def stored_session(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """The session kept in a config entry's data, or None when there is none to reuse."""
    session = data.get(CONF_SESSION)
    if not isinstance(session, Mapping) or not session.get("iotToken"):
        return None
    issued_at = session.get(SESSION_ISSUED_AT)
    if isinstance(issued_at, bool) or not isinstance(issued_at, (int, float)):
        return None
    session = dict(session)
    # The config flow has just created it and listed the devices with it: the
    # setup that follows reuses it, and the coordinator stores it without the mark
    from_config_flow = session.pop(SESSION_FROM_CONFIG_FLOW, False)
    if session.get(SESSION_REGION_FALLBACK) and not from_config_flow:
        # Created on the fallback gateway of a failed region discovery: a new
        # login retries the discovery instead of keeping that gateway for good
        return None
    return session


@dataclass
class AigostarDeviceData:
    """Snapshot of a single Aigostar device from Alibaba Cloud IoT."""

    iot_id: str
    raw_device: dict[str, Any]
    online: bool
    properties: dict[str, Any] = field(default_factory=dict)
    poll_started_mono: float = 0.0
    device_type: str = DEVICE_TYPE_LIGHT
    type_confirmed: bool = False  # True once the TSL properties proved the type


class AigostarCoordinator(DataUpdateCoordinator[dict[str, AigostarDeviceData]]):
    """Centralized coordinator that tracks real online status and TSL properties."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        email: str,
        password: str,
        app_key: str,
        app_secret: str,
        session: dict[str, Any],
    ) -> None:
        kwargs: dict[str, Any] = {
            "name": DOMAIN,
            "update_interval": timedelta(seconds=SCAN_INTERVAL_SECONDS),
        }
        if "config_entry" in inspect.signature(DataUpdateCoordinator.__init__).parameters:
            kwargs["config_entry"] = entry

        super().__init__(hass, _LOGGER, **kwargs)

        self.entry = entry
        self._email = email
        self._password = password
        self._app_key = app_key
        self._app_secret = app_secret

        # The session as the cloud last gave it. A session restored from the
        # config entry (see stored_session) carries when it was issued.
        self._session: dict[str, Any] = {
            key: value for key, value in session.items() if key != SESSION_ISSUED_AT
        }
        self._iot_token: str = session["iotToken"]
        self._refresh_token: str = session.get("refreshToken", "")
        self._identity_id: str = session.get("identityId", "")
        self._token_expire: int = int(session.get("iotTokenExpire", 7200))
        self._token_created: float = float(session.get(SESSION_ISSUED_AT) or time.time())
        # IoT gateway of the account's region, from the login; None keeps the
        # API client's default gateway (eu-central-1)
        self._api_base_url: str | None = self._session.get("apiBaseUrl") or None
        self._token_lock = asyncio.Lock()
        self._last_refresh_failure_mono: float | None = None
        self._last_refresh_error: Exception | None = None
        # The iotToken the last successful refresh issued, and whether the
        # device list refused a token a refresh had just issued at the last
        # poll (see _async_call_with_auth_retry: refused at two polls in a row,
        # it means a full login)
        self._refreshed_token: str | None = None
        self._refreshed_token_refused = False
        self._async_store_session()

    # ------------------------------------------------------------------
    # IoT gateway
    # ------------------------------------------------------------------

    @property
    def api_base_url(self) -> str:
        """The IoT gateway every call of this account goes to."""
        return self._api_base_url or BASE_URL

    def _on_account_gateway(self, func: Callable[..., T]) -> Callable[..., T]:
        """func sent to the account's IoT gateway, when the login reported one.

        A session exists only in the region that created it (error 26101), so
        every call that carries the iotToken, its refresh included, must go there.
        """
        if self._api_base_url is None:
            return func
        return functools.partial(func, base_url=self._api_base_url)

    # ------------------------------------------------------------------
    # Token lifecycle
    # ------------------------------------------------------------------

    def _in_refresh_cooldown(self) -> bool:
        return (
            self._last_refresh_failure_mono is not None
            and (time.monotonic() - self._last_refresh_failure_mono)
            < TOKEN_REFRESH_FAILURE_COOLDOWN_SECONDS
        )

    def _start_refresh_cooldown(self, refused_token: str, exc: Exception) -> None:
        """Renew nothing before the cooldown ends: the device list refused a login's token.

        Only while that token is still the current one, so a renewal another
        call made in the meantime is left alone. There is no await in here, so
        no other task can run between the check and the two writes.
        """
        if self._iot_token == refused_token:
            self._last_refresh_failure_mono = time.monotonic()
            self._last_refresh_error = exc

    def _async_store_session(self) -> None:
        """Keep the session in the config entry, so that the next start can reuse it."""
        stored = session_to_store(self._session, self._token_created)
        if self.entry.data.get(CONF_SESSION) != stored:
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_SESSION: stored}
            )

    def _apply_session(self, session: dict[str, Any], *, keep_refresh_fallback: bool) -> str:
        # A refresh may leave out what did not change: keep it in the session.
        # Not the lifetime, which belongs to the token it came with: a new token
        # without one gets the default. A full login replaces the whole session.
        base = (
            {key: value for key, value in self._session.items() if key != "iotTokenExpire"}
            if keep_refresh_fallback
            else {}
        )
        self._session = {**base, **session}
        # Read from the merged session, so memory and storage always agree
        self._iot_token = self._session["iotToken"]
        self._refresh_token = self._session.get("refreshToken", "")
        self._identity_id = self._session.get("identityId", "")
        self._token_expire = int(self._session.get("iotTokenExpire", 7200))
        # A refresh answer carries no gateway, so the merged session keeps the
        # one it had; a full login brings the gateway it created the session on
        self._api_base_url = self._session.get("apiBaseUrl") or None
        self._token_created = time.time()
        self._last_refresh_failure_mono = None
        self._last_refresh_error = None
        self._async_store_session()
        return self._iot_token

    async def _async_refresh_token_locked(self, *, full_login: bool = False) -> str:
        """Refresh iotToken or fall back to full login (must hold _token_lock).

        With full_login the refresh is skipped: the cloud refused the token a
        refresh has just issued, and only a full login makes a new session.
        """
        try:
            if not full_login and self._refresh_token and self._identity_id:
                try:
                    new_session = await self.hass.async_add_executor_job(
                        self._on_account_gateway(refresh_iot_token_sync),
                        self._refresh_token,
                        self._identity_id,
                        self._app_key,
                        self._app_secret,
                    )
                    token = self._apply_session(new_session, keep_refresh_fallback=True)
                    self._refreshed_token = token
                    _LOGGER.info("Aigostar: iotToken refreshed successfully")
                    return token
                except Exception as exc:
                    _LOGGER.warning(
                        "Aigostar: token refresh failed, retrying with full login: %s",
                        exc,
                    )

            new_session = await self.hass.async_add_executor_job(
                full_login_sync,
                self._email,
                self._password,
                self._app_key,
                self._app_secret,
            )
            token = self._apply_session(new_session, keep_refresh_fallback=False)
            _LOGGER.info("Aigostar: iotToken obtained via re-login")
            return token
        except Exception as exc:
            self._last_refresh_failure_mono = time.monotonic()
            self._last_refresh_error = exc
            raise

    async def _async_ensure_valid_token(self) -> None:
        """Proactively renew iotToken before expiration, respecting failure cooldown."""
        if time.time() - self._token_created < self._token_expire - TOKEN_REFRESH_MARGIN_SECONDS:
            return
        if self._in_refresh_cooldown():
            return
        async with self._token_lock:
            if time.time() - self._token_created < self._token_expire - TOKEN_REFRESH_MARGIN_SECONDS:
                return
            if self._in_refresh_cooldown():
                return
            try:
                await self._async_refresh_token_locked()
            except Exception as exc:
                _LOGGER.error("Aigostar: proactive token refresh failed: %s", exc)

    async def _async_force_refresh_token(
        self, failed_token: str, *, full_login: bool = False
    ) -> str:
        """Force token renewal after an authentication error from Alibaba IoT.

        With full_login the renewal is a full login, not a refresh.
        """
        async with self._token_lock:
            if self._iot_token != failed_token:
                return self._iot_token
            if self._in_refresh_cooldown():
                if self._last_refresh_error is not None:
                    raise self._last_refresh_error
                raise RuntimeError("Token refresh skipped during failure cooldown")
            return await self._async_refresh_token_locked(full_login=full_login)

    async def _async_call_with_auth_retry(
        self,
        func: Callable[..., T],
        *args: Any,
        relogin_if_refresh_refused: bool = False,
    ) -> T:
        """Run a sync IoT API call in the executor, refreshing iotToken once on auth errors.

        With relogin_if_refresh_refused (the device list), a token a refresh has
        just issued and the list refuses ends in one full login and a last try,
        when the list refuses it again at the next poll: the cloud answered the
        refresh but does not take its token, so refreshing at every poll would
        never recover. Waiting for the next poll spares a login (the one call
        that can ask for a verification code) when the refusal was a passing
        one. At the first refresh the login runs at once: a failed setup builds
        a new coordinator, which would refresh again and never log in.
        Per-device calls never log in: they can be refused while the session is
        good (issue #27), and a login would then run at every poll and change
        nothing.
        """
        token = self._iot_token
        try:
            return await self.hass.async_add_executor_job(
                self._on_account_gateway(func), *args, token
            )
        except AlibabaIoTError as exc:
            if exc.code not in AUTH_ERROR_CODES:
                raise
            if (
                relogin_if_refresh_refused
                and self._refreshed_token_refused
                and self._iot_token == self._refreshed_token
            ):
                # Refused at the last poll right after its refresh, and the
                # current token still comes from a refresh: log in now
                return await self._async_relogin_and_retry(func, args, token, exc.code)
            _LOGGER.info(
                "Aigostar: auth error (code=%s), refreshing iotToken and retrying",
                exc.code,
            )
            new_token = await self._async_force_refresh_token(failed_token=token)
            renewed_by_refresh = new_token == self._refreshed_token
            try:
                # After a re-login the gateway is the one that login reported
                return await self.hass.async_add_executor_job(
                    self._on_account_gateway(func), *args, new_token
                )
            except AlibabaIoTError as retry_exc:
                if not (relogin_if_refresh_refused and retry_exc.code in AUTH_ERROR_CODES):
                    raise
                if not renewed_by_refresh:
                    # The token came from a full login (the refresh failed, here
                    # or in a concurrent call) and the device list refuses it
                    # too: no login at every poll, wait for the cooldown
                    self._start_refresh_cooldown(new_token, retry_exc)
                    raise
                if self.data is None:
                    return await self._async_relogin_and_retry(
                        func, args, new_token, retry_exc.code
                    )
                _LOGGER.warning(
                    "Aigostar: the cloud refused the iotToken a refresh has just issued "
                    "(code=%s); logging in at the next poll if it is refused again",
                    retry_exc.code,
                )
                self._refreshed_token_refused = True
                raise

    async def _async_relogin_and_retry(
        self,
        func: Callable[..., T],
        args: tuple[Any, ...],
        refused_token: str,
        refused_code: int,
    ) -> T:
        """One full login after the token a refresh issued was refused, then a last try.

        The login goes through the token lock and the failure cooldown, so
        concurrent calls share it and a failed login is not retried before the
        cooldown ends. The cooldown starts only once a login's token has been
        refused.
        """
        _LOGGER.warning(
            "Aigostar: the refreshed iotToken was refused too (code=%s), logging in again",
            refused_code,
        )
        token = await self._async_force_refresh_token(failed_token=refused_token, full_login=True)
        if token == self._refreshed_token:
            # Another call (a command, a TSL read) was refused with the same
            # token first and renewed it with a refresh, so no login was made:
            # try that token, and log in if the device list refuses it as well
            try:
                return await self.hass.async_add_executor_job(
                    self._on_account_gateway(func), *args, token
                )
            except AlibabaIoTError as exc:
                if exc.code not in AUTH_ERROR_CODES:
                    raise
                token = await self._async_force_refresh_token(failed_token=token, full_login=True)
        try:
            return await self.hass.async_add_executor_job(
                self._on_account_gateway(func), *args, token
            )
        except AlibabaIoTError as exc:
            if exc.code in AUTH_ERROR_CODES:
                # Refused after a new login as well: renew nothing before the
                # cooldown ends, instead of a login at every poll
                self._start_refresh_cooldown(token, exc)
            raise

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------

    async def _async_fetch_online_properties(
        self,
        sem: asyncio.Semaphore,
        iot_id: str,
        prev_props: dict[str, Any],
    ) -> tuple[str, bool, dict[str, Any]]:
        """Fetch TSL properties for a device reported online by listBindingByAccount."""
        async with sem:
            try:
                props = await self._async_call_with_auth_retry(
                    get_device_properties_sync,
                    iot_id,
                    self._app_key,
                    self._app_secret,
                )
                return iot_id, True, props
            except AlibabaIoTError as exc:
                if exc.code == IOT_ERR_DEVICE_OFFLINE:
                    _LOGGER.debug("Aigostar [%s] went offline during poll (9201)", iot_id)
                else:
                    _LOGGER.warning("Aigostar [%s] update failed: %s", iot_id, exc)
                return iot_id, False, prev_props
            except Exception as exc:
                _LOGGER.warning("Aigostar [%s] update failed: %s", iot_id, exc)
                return iot_id, False, prev_props

    async def _async_update_data(self) -> dict[str, AigostarDeviceData]:
        """Fetch real online status for all devices, and TSL properties only for online ones."""
        await self._async_ensure_valid_token()
        poll_started = time.monotonic()

        try:
            # The device list is the call that proves the session: if even a
            # freshly refreshed token is refused here at two polls in a row (at
            # once at the first refresh), it ends in a full login
            devices = await self._async_call_with_auth_retry(
                list_devices_sync,
                self._app_key,
                self._app_secret,
                relogin_if_refresh_refused=True,
            )
            # The list took the token: a refusal at an earlier poll was a passing one
            self._refreshed_token_refused = False
        except (AigostarAuthError, NeedSecurityCodeError) as exc:
            if self.data is None:
                # First refresh, at setup: the stored session was refused and so
                # was a new login. Fail as a login refused at setup does, instead
                # of retrying the login at every setup retry.
                raise ConfigEntryAuthFailed(f"Aigostar authentication failed: {exc}") from exc
            raise UpdateFailed(f"Error communicating with Alibaba Cloud IoT: {exc}") from exc
        except Exception as exc:
            raise UpdateFailed(f"Error communicating with Alibaba Cloud IoT: {exc}") from exc

        prev_data: dict[str, AigostarDeviceData] = self.data or {}
        sem = asyncio.Semaphore(MAX_CONCURRENT_PROPERTY_POLLS)

        online_tasks = []
        valid_devices: list[dict[str, Any]] = []

        for dev in devices:
            iot_id = dev.get("iotId")
            if not iot_id:
                continue
            valid_devices.append(dev)
            if dev.get("status") == DEVICE_STATUS_ONLINE:
                prev_props = prev_data[iot_id].properties if iot_id in prev_data else {}
                online_tasks.append(
                    self._async_fetch_online_properties(sem, iot_id, prev_props)
                )

        fetched_map: dict[str, tuple[bool, dict[str, Any]]] = {}
        if online_tasks:
            results = await asyncio.gather(*online_tasks)
            for iot_id, is_online, props in results:
                fetched_map[iot_id] = (is_online, props)

        new_data: dict[str, AigostarDeviceData] = {}
        for dev in valid_devices:
            iot_id = dev["iotId"]
            nick = dev.get("nickName") or dev.get("deviceName") or iot_id[:12]
            prev = prev_data.get(iot_id)

            if iot_id in fetched_map:
                is_online, props = fetched_map[iot_id]
            else:
                # Device is offline (e.g. wall switch / Sonoff cut power).
                # Do NOT query /thing/properties/get because Alibaba returns cached shadow state.
                is_online = False
                props = prev.properties if prev else {}

            if prev is not None and prev.online != is_online:
                _LOGGER.debug(
                    "Aigostar [%s] (%s) is now %s",
                    iot_id,
                    nick,
                    "online" if is_online else "offline",
                )

            device_type, type_confirmed = resolve_device_type(
                (prev.device_type, prev.type_confirmed) if prev else None,
                self._registered_device_type(iot_id) if prev is None else None,
                dev,
                props,
            )
            if prev is None or prev.device_type != device_type:
                _LOGGER.log(
                    logging.INFO if device_type == DEVICE_TYPE_GATEWAY else logging.DEBUG,
                    "Aigostar [%s] (%s) classified as %s (properties: %s)",
                    iot_id,
                    nick,
                    device_type,
                    sorted(props),
                )

            new_data[iot_id] = AigostarDeviceData(
                iot_id=iot_id,
                raw_device=dev,
                online=is_online,
                properties=props,
                poll_started_mono=poll_started,
                device_type=device_type,
                type_confirmed=type_confirmed,
            )

        return new_data

    def _registered_device_type(self, iot_id: str) -> str | None:
        """Type of the main entity this device already has in the registry.

        A device offline when Home Assistant starts keeps the entities it had
        (a light stays a light, a fan a fan) instead of being guessed from its
        metadata, which only decides for devices never seen before. The air
        fryer's main entity is its cooking switch, the only switch whose
        unique_id has that suffix.
        """
        registry = er.async_get(self.hass)
        for domain, suffix, device_type in (
            ("fan", None, DEVICE_TYPE_FAN),
            ("water_heater", None, DEVICE_TYPE_KETTLE),
            ("switch", FRYER_COOKING_SUFFIX, DEVICE_TYPE_AIR_FRYER),
            ("light", None, DEVICE_TYPE_LIGHT),
        ):
            unique_id = iot_id if suffix is None else f"{iot_id}_{suffix}"
            if registry.async_get_entity_id(domain, DOMAIN, unique_id) is not None:
                return device_type
        return None

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def async_set_device_properties(
        self,
        iot_id: str,
        items: dict[str, Any],
    ) -> bool:
        """Send TSL properties to a device. Returns False if the device is offline/unreachable."""
        try:
            await self._async_call_with_auth_retry(
                set_device_properties_sync,
                iot_id,
                items,
                self._app_key,
                self._app_secret,
            )
            if self.data and iot_id in self.data:
                self.data[iot_id].online = True
            return True

        except AlibabaIoTError as exc:
            if exc.code == IOT_ERR_DEVICE_OFFLINE:
                _LOGGER.debug(
                    "Aigostar [%s] command ignored because device is offline (9201)",
                    iot_id,
                )
            else:
                _LOGGER.warning("Aigostar command failed [%s]: %s", iot_id, exc)
            if self.data and iot_id in self.data:
                self.data[iot_id].online = False
            return False

        except Exception as exc:
            _LOGGER.warning("Aigostar command failed [%s]: %s", iot_id, exc)
            if self.data and iot_id in self.data:
                self.data[iot_id].online = False
            return False

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    async def async_fetch_device_properties(self, iot_id: str) -> dict[str, Any]:
        """Read a device's properties now, offline devices included (cached shadow)."""
        return await self._async_call_with_auth_retry(
            get_device_properties_sync,
            iot_id,
            self._app_key,
            self._app_secret,
        )

    async def async_fetch_product_tsl(self, iot_id: str) -> tuple[str, Any]:
        """Read the TSL of the product a device belongs to: (apiVer that answered, TSL)."""
        return await self._async_call_with_auth_retry(
            get_thing_tsl_sync,
            iot_id,
            self._app_key,
            self._app_secret,
        )
