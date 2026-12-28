"""DataUpdateCoordinator for Aigostar smart devices."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import math
import time
from typing import Any, TypeVar

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .alibaba_api import (
    BASE_URL,
    AigostarAuthError,
    AigostarCloud,
    AigostarError,
    AlibabaIoTError,
    NeedSecurityCodeError,
    is_valid_iot_base_url,
)
from .const import (
    COMMAND_SHADOW_GRACE_SECONDS,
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
    SESSION_ISSUED_AT,
    SESSION_REGION_FALLBACK,
    STORED_SESSION_KEYS,
)
from .devices import device_name, resolve_device_type

_LOGGER = logging.getLogger(__name__)

T = TypeVar("T")

AUTH_ERROR_CODES = {IOT_ERR_UNAUTHORIZED, IOT_ERR_REQUEST_REQUIRED}
DATA_HTTP_SESSION = f"{DOMAIN}_http_session"
MAX_CONCURRENT_PROPERTY_POLLS = 8
TOKEN_REFRESH_MARGIN_SECONDS = 1800
TOKEN_REFRESH_FAILURE_COOLDOWN_SECONDS = 180.0
DEFAULT_TOKEN_EXPIRE_SECONDS = 7200


def async_get_aigostar_clientsession(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Return a shared cookie-less aiohttp ClientSession owned and closed by Home Assistant."""
    hass.data.setdefault(DOMAIN, {})
    session: aiohttp.ClientSession | None = hass.data.get(DATA_HTTP_SESSION)
    if session is None or getattr(session, "closed", False):
        session = async_create_clientsession(
            hass,
            cookie_jar=aiohttp.DummyCookieJar(),
        )
        hass.data[DATA_HTTP_SESSION] = session
    return session


def account_unique_id(identity_id: Any, email: str) -> str:
    """Stable unique_id of an Aigostar account: cloud identityId, or normalized email."""
    ident = str(identity_id or "").strip()
    if ident:
        return ident
    return str(email or "").strip().lower()


def _parse_token_expire(value: Any) -> int:
    """Parse iotTokenExpire defensively, returning DEFAULT_TOKEN_EXPIRE_SECONDS on garbage/null."""
    if isinstance(value, bool) or value is None:
        return DEFAULT_TOKEN_EXPIRE_SECONDS
    try:
        number = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TOKEN_EXPIRE_SECONDS
    if not math.isfinite(number) or int(number) <= 0:
        return DEFAULT_TOKEN_EXPIRE_SECONDS
    return int(number)


def session_to_store(session: Mapping[str, Any], issued_at: float) -> dict[str, Any]:
    """What the config entry keeps of a cloud session: its STORED_SESSION_KEYS and when it was issued."""
    stored = {key: session[key] for key in STORED_SESSION_KEYS if key in session}
    stored[SESSION_ISSUED_AT] = issued_at
    return stored


def stored_session(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """The session kept in a config entry's data, or None when there is none to reuse."""
    session = data.get(CONF_SESSION)
    if not isinstance(session, Mapping):
        return None
    iot_token = session.get("iotToken")
    if not isinstance(iot_token, str) or not iot_token.strip():
        return None
    issued_at = session.get(SESSION_ISSUED_AT)
    if (
        isinstance(issued_at, bool)
        or not isinstance(issued_at, (int, float))
        or not math.isfinite(issued_at)
    ):
        return None
    api_base_url = session.get("apiBaseUrl")
    if api_base_url is not None and not is_valid_iot_base_url(api_base_url):
        _LOGGER.warning("Aigostar: ignoring stored session with invalid apiBaseUrl %r", api_base_url)
        return None
    return dict(session)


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
    last_command_mono: float | None = None
    command_grace_seconds: float = COMMAND_SHADOW_GRACE_SECONDS
    optimistic_properties: dict[str, Any] = field(default_factory=dict)
    last_offline_mono: float | None = None


class AigostarCoordinator(DataUpdateCoordinator[dict[str, AigostarDeviceData]]):
    """Centralized coordinator that tracks real online status, TSL properties, and token renewal."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        cloud: AigostarCloud,
        session: Mapping[str, Any],
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
            config_entry=entry,
        )

        self.entry = entry
        self.cloud = cloud
        self._is_shutdown = False

        self._session: dict[str, Any] = {
            key: value
            for key, value in session.items()
            if key != SESSION_ISSUED_AT
        }
        self._iot_token: str = str(session["iotToken"])
        self._refresh_token: str = str(session.get("refreshToken") or "")
        self._identity_id: str = str(session.get("identityId") or "")
        self._token_expire: int = _parse_token_expire(session.get("iotTokenExpire"))
        raw_issued = session.get(SESSION_ISSUED_AT)
        now_wall = time.time()
        self._token_created: float = (
            float(raw_issued)
            if not isinstance(raw_issued, bool)
            and isinstance(raw_issued, (int, float))
            and math.isfinite(raw_issued)
            and raw_issued > 0
            else now_wall
        )
        # Fixed wall-to-monotonic offset so token age advances purely with time.monotonic()
        self._clock_offset: float = now_wall - time.monotonic()

        raw_base_url = self._session.get("apiBaseUrl")
        self._api_base_url: str | None = (
            raw_base_url if is_valid_iot_base_url(raw_base_url) else None
        )
        self._token_lock = asyncio.Lock()
        self._last_refresh_failure_mono: float | None = None
        self._last_refresh_error: Exception | None = None
        self._refreshed_token: str | None = None
        self._refreshed_token_refused = False

        # Log-once tracking for per-device property poll errors
        self._failed_poll_devices: set[str] = set()
        # Static TSL cache keyed by productKey
        self._tsl_cache: dict[str, tuple[str, Any]] = {}

    async def async_shutdown(self) -> None:
        """Stop coordinator timers and prevent late session writes after unload."""
        self._is_shutdown = True
        shutdown = getattr(super(), "async_shutdown", None)
        if shutdown is not None:
            await shutdown()

    # ------------------------------------------------------------------
    # IoT gateway & diagnostics telemetry
    # ------------------------------------------------------------------

    @property
    def api_base_url(self) -> str:
        """The IoT gateway every call of this account goes to."""
        return self._api_base_url or BASE_URL

    @property
    def iot_token(self) -> str:
        """Current active iotToken in memory."""
        return self._iot_token

    @property
    def refresh_token(self) -> str:
        """Current active refreshToken in memory."""
        return self._refresh_token

    @property
    def region_fallback(self) -> bool:
        """True if this session was created on the fallback EU gateway."""
        return bool(self._session.get(SESSION_REGION_FALLBACK))

    @property
    def token_expires_in_seconds(self) -> int:
        """Estimated remaining lifetime of the current iotToken in seconds."""
        elapsed = (self._clock_offset + time.monotonic()) - self._token_created
        return max(0, round(self._token_expire - elapsed))

    def _gateway_kwargs(self) -> dict[str, Any]:
        return {} if self._api_base_url is None else {"base_url": self._api_base_url}

    # ------------------------------------------------------------------
    # Token lifecycle (refreshToken + UI reauth, no stored password)
    # ------------------------------------------------------------------

    def _in_refresh_cooldown(self) -> bool:
        return (
            self._last_refresh_failure_mono is not None
            and (time.monotonic() - self._last_refresh_failure_mono)
            < TOKEN_REFRESH_FAILURE_COOLDOWN_SECONDS
        )

    def _refresh_threshold_seconds(self) -> float:
        """Elapsed seconds after which proactive renewal runs (safe even for short TTLs)."""
        margin = min(TOKEN_REFRESH_MARGIN_SECONDS, self._token_expire // 2)
        return float(max(60, self._token_expire - margin))

    def _token_age_seconds(self) -> float:
        return (self._clock_offset + time.monotonic()) - self._token_created

    def _async_store_session(self) -> None:
        """Persist the active session in ConfigEntry.data if entry is still loaded."""
        if self._is_shutdown:
            return
        get_entry = getattr(self.hass.config_entries, "async_get_entry", None)
        if callable(get_entry) and get_entry(self.entry.entry_id) is None:
            return
        stored = session_to_store(self._session, self._token_created)
        if self.entry.data.get(CONF_SESSION) != stored:
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_SESSION: stored}
            )

    def _apply_session(self, session: Mapping[str, Any], *, keep_refresh_fallback: bool) -> str:
        base = (
            {key: value for key, value in self._session.items() if key != "iotTokenExpire"}
            if keep_refresh_fallback
            else {}
        )
        self._session = {**base, **session}
        self._iot_token = str(self._session["iotToken"])
        self._refresh_token = str(self._session.get("refreshToken") or "")
        self._identity_id = str(self._session.get("identityId") or "")
        self._token_expire = _parse_token_expire(self._session.get("iotTokenExpire"))
        raw_base_url = self._session.get("apiBaseUrl")
        self._api_base_url = raw_base_url if is_valid_iot_base_url(raw_base_url) else None
        now_wall = time.time()
        self._token_created = now_wall
        self._clock_offset = now_wall - time.monotonic()
        self._last_refresh_failure_mono = None
        self._last_refresh_error = None
        self._async_store_session()
        return self._iot_token

    async def _async_refresh_token_locked(self) -> str:
        """Renew iotToken using refreshToken (must hold _token_lock).

        Raises ConfigEntryAuthFailed when the refresh token is missing or rejected
        by the cloud so Home Assistant prompts the user to re-authenticate via UI.
        Transient network failures enter the 180s cooldown without demanding reauth.
        """
        if not self._refresh_token or not self._identity_id:
            raise ConfigEntryAuthFailed(
                "Aigostar session expired and has no refresh token; please re-authenticate"
            )
        try:
            new_session = await self.cloud.refresh_session(
                self._refresh_token,
                self._identity_id,
                **self._gateway_kwargs(),
            )
        except (AigostarAuthError, NeedSecurityCodeError, AlibabaIoTError) as exc:
            raise ConfigEntryAuthFailed(
                f"Aigostar session expired ({exc}); please re-authenticate"
            ) from exc
        except Exception as exc:
            self._last_refresh_failure_mono = time.monotonic()
            self._last_refresh_error = exc
            raise

        token = self._apply_session(new_session, keep_refresh_fallback=True)
        self._refreshed_token = token
        _LOGGER.info("Aigostar [%s]: iotToken refreshed successfully", self.entry.entry_id[:8])
        return token

    async def _async_ensure_valid_token(self) -> None:
        """Proactively renew iotToken before expiration, respecting failure cooldown."""
        if self._token_age_seconds() < self._refresh_threshold_seconds():
            return
        if self._in_refresh_cooldown():
            return
        async with self._token_lock:
            if self._token_age_seconds() < self._refresh_threshold_seconds():
                return
            if self._in_refresh_cooldown():
                return
            try:
                await self._async_refresh_token_locked()
            except ConfigEntryAuthFailed:
                raise
            except Exception as exc:
                log_fn = _LOGGER.warning if self.last_update_success else _LOGGER.debug
                log_fn(
                    "Aigostar [%s]: proactive token refresh failed: %s",
                    self.entry.entry_id[:8],
                    exc,
                )

    async def _async_force_refresh_token(self, failed_token: str) -> str:
        """Force token renewal after an authentication error from Alibaba IoT."""
        async with self._token_lock:
            if self._iot_token != failed_token:
                return self._iot_token
            if self._in_refresh_cooldown():
                if self._last_refresh_error is not None:
                    raise self._last_refresh_error
                raise AigostarError("Token refresh skipped during failure cooldown")
            return await self._async_refresh_token_locked()

    async def _async_call_with_auth_retry(
        self,
        func: Callable[..., Awaitable[T]],
        *args: Any,
        escalate_if_refresh_refused: bool = False,
        refresh_on_auth_error: bool = True,
    ) -> T:
        """Execute an async IoT API call, renewing iotToken once on 401/20050 when allowed."""
        token = self._iot_token
        try:
            return await func(*args, token, **self._gateway_kwargs())
        except AlibabaIoTError as exc:
            if not refresh_on_auth_error or exc.code not in AUTH_ERROR_CODES:
                raise
            if (
                escalate_if_refresh_refused
                and self._refreshed_token_refused
                and self._iot_token == self._refreshed_token
            ):
                raise ConfigEntryAuthFailed(
                    f"Aigostar cloud refused refreshed session token twice (code={exc.code}); "
                    "please re-authenticate"
                ) from exc

            _LOGGER.info(
                "Aigostar [%s]: auth error (code=%s), refreshing iotToken and retrying",
                self.entry.entry_id[:8],
                exc.code,
            )
            new_token = await self._async_force_refresh_token(failed_token=token)
            try:
                return await func(*args, new_token, **self._gateway_kwargs())
            except AlibabaIoTError as retry_exc:
                if not (escalate_if_refresh_refused and retry_exc.code in AUTH_ERROR_CODES):
                    raise
                if self.data is None:
                    raise ConfigEntryAuthFailed(
                        f"Aigostar cloud refused refreshed session token at setup "
                        f"(code={retry_exc.code}); please re-authenticate"
                    ) from retry_exc
                _LOGGER.warning(
                    "Aigostar [%s]: cloud refused newly refreshed iotToken (code=%s); "
                    "will request re-authentication if refused again at next poll",
                    self.entry.entry_id[:8],
                    retry_exc.code,
                )
                self._refreshed_token_refused = True
                raise

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------

    async def _async_fetch_online_properties(
        self,
        sem: asyncio.Semaphore,
        iot_id: str,
        prev_props: dict[str, Any],
        verified_list_token: str,
    ) -> tuple[str, bool, dict[str, Any]]:
        """Fetch TSL properties for a device reported online by listBindingByAccount.

        Because list_devices just proved verified_list_token is valid in this
        same poll cycle, a per-device 401/20050 (issue #27) does NOT trigger
        token rotation or config entry disk writes.
        """
        async with sem:
            try:
                props = await self._async_call_with_auth_retry(
                    self.cloud.get_properties,
                    iot_id,
                    refresh_on_auth_error=(self._iot_token != verified_list_token),
                )
                if iot_id in self._failed_poll_devices:
                    self._failed_poll_devices.discard(iot_id)
                    _LOGGER.info("Aigostar [%s] property polling recovered", iot_id[:8])
                return iot_id, True, props
            except AlibabaIoTError as exc:
                if exc.code == IOT_ERR_DEVICE_OFFLINE:
                    _LOGGER.debug("Aigostar [%s] went offline during poll (9201)", iot_id[:8])
                    return iot_id, False, prev_props
                if iot_id not in self._failed_poll_devices:
                    self._failed_poll_devices.add(iot_id)
                    _LOGGER.warning("Aigostar [%s] update failed: %s", iot_id[:8], exc)
                else:
                    _LOGGER.debug("Aigostar [%s] update still failing: %s", iot_id[:8], exc)
                is_online = exc.code not in AUTH_ERROR_CODES and bool(prev_props)
                return iot_id, is_online, prev_props
            except Exception as exc:
                if iot_id not in self._failed_poll_devices:
                    self._failed_poll_devices.add(iot_id)
                    _LOGGER.warning("Aigostar [%s] update failed: %s", iot_id[:8], exc)
                else:
                    _LOGGER.debug("Aigostar [%s] update still failing: %s", iot_id[:8], exc)
                return iot_id, bool(prev_props), prev_props

    async def _async_update_data(self) -> dict[str, AigostarDeviceData]:
        """Fetch real online status for all devices, and TSL properties only for online ones."""
        await self._async_ensure_valid_token()
        poll_started = time.monotonic()

        try:
            devices = await self._async_call_with_auth_retry(
                self.cloud.list_devices,
                escalate_if_refresh_refused=True,
            )
            self._refreshed_token_refused = False
        except ConfigEntryAuthFailed:
            raise
        except (AigostarAuthError, NeedSecurityCodeError) as exc:
            raise ConfigEntryAuthFailed(f"Aigostar authentication failed: {exc}") from exc
        except Exception as exc:
            raise UpdateFailed(f"Error communicating with Alibaba Cloud IoT: {exc}") from exc

        verified_token = self._iot_token
        self._async_store_session()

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
                prev_props = dict(prev_data[iot_id].properties) if iot_id in prev_data else {}
                online_tasks.append(
                    self._async_fetch_online_properties(sem, iot_id, prev_props, verified_token)
                )

        fetched_map: dict[str, tuple[bool, dict[str, Any]]] = {}
        if online_tasks:
            results = await asyncio.gather(*online_tasks)
            for iot_id, is_online, props in results:
                fetched_map[iot_id] = (is_online, props)

        active_product_keys: set[str] = set()
        new_data: dict[str, AigostarDeviceData] = {}
        for dev in valid_devices:
            iot_id = dev["iotId"]
            if pk := dev.get("productKey"):
                active_product_keys.add(str(pk))
            nick = device_name(dev, iot_id)
            prev = prev_data.get(iot_id)

            if iot_id in fetched_map:
                is_online, props = fetched_map[iot_id]
            else:
                # Device is offline (e.g. wall switch / Sonoff cut power).
                # Do NOT query /thing/properties/get because Alibaba returns cached shadow state.
                is_online = False
                props = dict(prev.properties) if prev else {}

            last_cmd_mono = prev.last_command_mono if prev else None
            cmd_grace_secs = (
                prev.command_grace_seconds if prev else COMMAND_SHADOW_GRACE_SECONDS
            )
            last_off_mono = prev.last_offline_mono if prev else None
            opt_props: dict[str, Any] = {}

            # Overlapping poll guards (symmetric for offline and successful commands)
            if last_off_mono is not None and last_off_mono > poll_started:
                is_online = False
            elif last_cmd_mono is not None and last_cmd_mono > poll_started:
                is_online = True

            # Preserve optimistic properties across all sibling entities during grace window
            if (
                prev
                and prev.optimistic_properties
                and last_cmd_mono is not None
                and poll_started < last_cmd_mono + cmd_grace_secs
            ):
                opt_props = dict(prev.optimistic_properties)
                if is_online:
                    props = {**props, **opt_props}

            if prev is not None and prev.online != is_online:
                _LOGGER.debug(
                    "Aigostar [%s] (%s) is now %s",
                    iot_id[:8],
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
                    iot_id[:8],
                    nick,
                    device_type,
                    sorted(props),
                )

            if prev is not None:
                self._sync_device_registry_metadata(prev.raw_device, dev, iot_id)

            new_data[iot_id] = AigostarDeviceData(
                iot_id=iot_id,
                raw_device=dev,
                online=is_online,
                properties=props,
                poll_started_mono=poll_started,
                device_type=device_type,
                type_confirmed=type_confirmed,
                last_command_mono=last_cmd_mono,
                command_grace_seconds=cmd_grace_secs,
                optimistic_properties=opt_props,
                last_offline_mono=last_off_mono,
            )

        # Bound TSL cache to active products and prune unbound devices from HA Device Registry
        for cached_pk in list(self._tsl_cache):
            if cached_pk not in active_product_keys:
                del self._tsl_cache[cached_pk]
        removed_ids = set(prev_data) - set(new_data)
        if removed_ids:
            self._remove_stale_devices(removed_ids)

        return new_data

    def _sync_device_registry_metadata(
        self, prev_raw: Mapping[str, Any], new_raw: Mapping[str, Any], iot_id: str
    ) -> None:
        """Propagate cloud nickName and firmwareVersion changes to HA's Device Registry."""
        get_dr = getattr(dr, "async_get", None)
        if not callable(get_dr):
            return
        old_name = device_name(dict(prev_raw), iot_id)
        new_name = device_name(dict(new_raw), iot_id)
        old_sw = prev_raw.get("firmwareVersion") or prev_raw.get("moduleVersion") or None
        new_sw = new_raw.get("firmwareVersion") or new_raw.get("moduleVersion") or None
        if old_name == new_name and old_sw == new_sw:
            return
        dev_reg = get_dr(self.hass)
        device = dev_reg.async_get_device(identifiers={(DOMAIN, iot_id)})
        if device is None:
            return
        updates: dict[str, Any] = {}
        if old_name != new_name:
            updates["name"] = new_name
        if old_sw != new_sw:
            updates["sw_version"] = new_sw
        if updates:
            dev_reg.async_update_device(device.id, **updates)

    def _remove_stale_devices(self, removed_ids: set[str]) -> None:
        """Detach devices unbound from this account from the config entry in Device Registry.

        Using remove_config_entry_id preserves shared devices still bound to
        another configured Aigostar account while removing devices owned solely
        by this entry.
        """
        get_dr = getattr(dr, "async_get", None)
        if not callable(get_dr):
            return
        dev_reg = get_dr(self.hass)
        for iot_id in removed_ids:
            self._failed_poll_devices.discard(iot_id)
            device = dev_reg.async_get_device(identifiers={(DOMAIN, iot_id)})
            if device is not None:
                _LOGGER.info(
                    "Aigostar [%s]: detaching device unbound from account", iot_id[:8]
                )
                dev_reg.async_update_device(
                    device.id, remove_config_entry_id=self.entry.entry_id
                )

    def _registered_device_type(self, iot_id: str) -> str | None:
        """Type of the main entity this device already has in the registry."""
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
        *,
        grace_seconds: float = COMMAND_SHADOW_GRACE_SECONDS,
        raise_on_error: bool = False,
    ) -> bool:
        """Send TSL properties to a device.

        Synchronizes optimistic properties and online state across all sibling
        entities of the same device. Only marks a device offline when the cloud
        reports IOT_ERR_DEVICE_OFFLINE (9201) or per-device auth refusal.
        """
        try:
            await self._async_call_with_auth_retry(
                self.cloud.set_properties,
                iot_id,
                items,
            )
        except ConfigEntryAuthFailed:
            self.entry.async_start_reauth(self.hass)
            if raise_on_error:
                raise HomeAssistantError(
                    "Aigostar session expired; please re-authenticate in Settings"
                ) from None
            return False
        except AlibabaIoTError as exc:
            if exc.code == IOT_ERR_DEVICE_OFFLINE:
                _LOGGER.debug(
                    "Aigostar [%s] command ignored because device is offline (9201)",
                    iot_id[:8],
                )
                self._mark_device_offline(iot_id)
                return False
            _LOGGER.warning("Aigostar command failed [%s]: %s", iot_id[:8], exc)
            if exc.code in AUTH_ERROR_CODES:
                self._mark_device_offline(iot_id)
            if raise_on_error:
                raise HomeAssistantError(f"Aigostar command failed: {exc}") from exc
            return False
        except Exception as exc:
            _LOGGER.warning("Aigostar command failed [%s]: %s", iot_id[:8], exc)
            if raise_on_error:
                raise HomeAssistantError(f"Aigostar command failed: {exc}") from exc
            return False

        now = time.monotonic()
        if self.data and iot_id in self.data:
            dev_data = self.data[iot_id]
            in_prev_grace = (
                dev_data.last_command_mono is not None
                and now < dev_data.last_command_mono + dev_data.command_grace_seconds
            )
            base_opt = dev_data.optimistic_properties if in_prev_grace else {}
            dev_data.online = True
            dev_data.last_command_mono = now
            dev_data.command_grace_seconds = grace_seconds
            dev_data.optimistic_properties = {**base_opt, **items}
            dev_data.last_offline_mono = None
            dev_data.properties = {**dev_data.properties, **items}
            self.async_update_listeners()
        return True

    def _mark_device_offline(self, iot_id: str) -> None:
        if self.data and iot_id in self.data:
            dev_data = self.data[iot_id]
            dev_data.online = False
            dev_data.last_offline_mono = time.monotonic()
            self.async_update_listeners()

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    async def async_fetch_device_properties(self, iot_id: str) -> dict[str, Any]:
        """Read a device's properties now, offline devices included (cached shadow)."""
        return await self._async_call_with_auth_retry(
            self.cloud.get_properties,
            iot_id,
        )

    async def async_fetch_product_tsl(
        self, iot_id: str, product_key: str | None = None
    ) -> tuple[str, Any]:
        """Read (and cache per productKey) the TSL of the product a device belongs to."""
        if product_key and product_key in self._tsl_cache:
            return self._tsl_cache[product_key]
        result = await self._async_call_with_auth_retry(
            self.cloud.get_tsl,
            iot_id,
        )
        if product_key:
            self._tsl_cache[product_key] = result
        return result


def get_coordinator(hass: HomeAssistant, entry: ConfigEntry) -> AigostarCoordinator:
    """Return the AigostarCoordinator of a loaded ConfigEntry."""
    runtime_data = getattr(entry, "runtime_data", None)
    if isinstance(runtime_data, AigostarCoordinator):
        return runtime_data
    return hass.data[DOMAIN][entry.entry_id]
