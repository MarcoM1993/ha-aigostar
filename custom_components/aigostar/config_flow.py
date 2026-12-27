"""Config flow for Aigostar — multi-account login, verification code, and UI reauthentication."""
from __future__ import annotations

from collections.abc import Mapping
import logging
import time
from typing import Any
import uuid

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .alibaba_api import (
    LEGACY_DEVICE_ID,
    AigostarAuthError,
    AigostarCloud,
    AigostarConnectionError,
    AigostarError,
    NeedSecurityCodeError,
)
from .const import (
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SESSION,
    DOMAIN,
    SESSION_FROM_CONFIG_FLOW,
)
from .coordinator import account_unique_id, session_to_store

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
    }
)

STEP_REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): str,
    }
)

STEP_VERIFY_SCHEMA = vol.Schema(
    {
        vol.Required("security_code"): str,
    }
)


def _mask_account(email: str) -> str:
    """Redact middle characters of an email or phone number for log output."""
    text = email.strip()
    if "@" in text:
        local, _, domain = text.partition("@")
        prefix = local[:1] if local else "?"
        return f"{prefix}***@{domain}"
    if len(text) > 4:
        return f"{text[:2]}***{text[-2:]}"
    return "***"


class AigostarConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow: email + password login, optional 2FA code, and reauthentication."""

    VERSION = 6

    def __init__(self) -> None:
        self._email: str = ""
        self._password: str = ""
        self._device_id: str = ""
        self._reauth_entry: ConfigEntry | None = None

    def _new_cloud_client(self) -> AigostarCloud:
        http_session = async_create_clientsession(
            self.hass, cookie_jar=aiohttp.DummyCookieJar()
        )
        return AigostarCloud(http_session, device_id=self._device_id or LEGACY_DEVICE_ID)

    def _email_already_configured(self, normalized_email: str) -> bool:
        for entry in self._async_current_entries():
            if self._reauth_entry is not None and entry.entry_id == self._reauth_entry.entry_id:
                continue
            if str(entry.data.get(CONF_EMAIL) or "").strip().lower() == normalized_email:
                return True
        return False

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            self._email = str(user_input[CONF_EMAIL]).strip()
            self._password = user_input[CONF_PASSWORD]
            if self._email_already_configured(self._email.lower()):
                return self.async_abort(reason="already_configured")
            if not self._device_id:
                self._device_id = uuid.uuid4().hex
            return await self._async_attempt_login(step_id="user", schema=STEP_USER_SCHEMA)

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        """Start UI reauthentication when refreshToken expires or is revoked."""
        self._reauth_entry = self._get_reauth_entry()
        self._email = str(
            entry_data.get(CONF_EMAIL) or self._reauth_entry.data.get(CONF_EMAIL) or ""
        ).strip()
        self._device_id = str(
            self._reauth_entry.data.get(CONF_DEVICE_ID) or LEGACY_DEVICE_ID
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for the account's password to issue a fresh session."""
        if user_input is not None:
            self._password = user_input[CONF_PASSWORD]
            return await self._async_attempt_login(
                step_id="reauth_confirm",
                schema=STEP_REAUTH_SCHEMA,
                placeholders={"email": self._email},
            )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            errors={},
            description_placeholders={"email": self._email},
        )

    async def _async_attempt_login(
        self,
        *,
        step_id: str,
        schema: vol.Schema,
        placeholders: dict[str, str] | None = None,
    ) -> FlowResult:
        errors: dict[str, str] = {}
        cloud = self._new_cloud_client()
        try:
            session = await cloud.login(self._email, self._password)
            return await self._finish_login(cloud, session)
        except NeedSecurityCodeError:
            _LOGGER.info("Server requires verification code for %s", _mask_account(self._email))
            try:
                await cloud.send_verification_code(self._email)
            except Exception as exc:
                _LOGGER.warning("Failed to send verification code: %s", exc)
                errors["base"] = "code_not_sent"
            else:
                return await self.async_step_verify()
        except AigostarAuthError as exc:
            _LOGGER.warning("Aigostar authentication rejected: %s", exc)
            errors["base"] = "invalid_auth"
        except (AigostarConnectionError, AigostarError) as exc:
            _LOGGER.warning("Aigostar connection error during login: %s", exc)
            errors["base"] = "cannot_connect"
        except Exception as exc:
            _LOGGER.exception("Unexpected Aigostar login error: %s", exc)
            errors["base"] = "unknown"
        finally:
            await cloud.async_close()

        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_verify(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Step 2: ask for the verification code sent via email (for both setup and reauth)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            code = str(user_input["security_code"]).strip()
            cloud = self._new_cloud_client()
            try:
                session = await cloud.login(self._email, self._password, code)
                return await self._finish_login(cloud, session)
            except (NeedSecurityCodeError, AigostarAuthError) as exc:
                _LOGGER.warning("Verification code rejected: %s", exc)
                errors["base"] = "invalid_code"
            except (AigostarConnectionError, AigostarError) as exc:
                _LOGGER.warning("Connection failed during verification: %s", exc)
                errors["base"] = "cannot_connect"
            except Exception as exc:
                _LOGGER.exception("Unexpected Aigostar verification error: %s", exc)
                errors["base"] = "unknown"
            finally:
                await cloud.async_close()

        return self.async_show_form(
            step_id="verify",
            data_schema=STEP_VERIFY_SCHEMA,
            errors=errors,
            description_placeholders={"email": self._email},
        )

    async def _finish_login(self, cloud: AigostarCloud, session: dict[str, Any]) -> FlowResult:
        """Verify IoT session by listing devices, then create or update the ConfigEntry."""
        devices = await cloud.list_devices(
            session["iotToken"], base_url=session.get("apiBaseUrl")
        )
        _LOGGER.info("Aigostar: login OK, %d devices found", len(devices))

        stored = session_to_store(session, time.time())
        stored[SESSION_FROM_CONFIG_FLOW] = True
        # Only email, per-entry device_id, and renewable session tokens are stored — never CONF_PASSWORD
        entry_data = {
            CONF_EMAIL: self._email,
            CONF_DEVICE_ID: self._device_id or LEGACY_DEVICE_ID,
            CONF_SESSION: stored,
        }
        unique_id = account_unique_id(session.get("identityId"), self._email)

        if self._reauth_entry is not None:
            existing_uid = self._reauth_entry.unique_id
            if (
                existing_uid
                and existing_uid != self._email.lower()
                and existing_uid != unique_id
            ):
                return self.async_abort(reason="reauth_account_mismatch")
            return self.async_update_reload_and_abort(
                self._reauth_entry,
                unique_id=unique_id,
                data=entry_data,
            )

        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=f"Aigostar ({self._email})",
            data=entry_data,
        )
