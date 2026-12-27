"""
Alibaba Cloud IoT / Aigostar cloud client (asyncio, aiohttp).

Login flow (reverse-engineered from the AigoSmart Android APK):
  1. POST uc.aigostar.com/v1.0/connect/token       -> access_token
  2. GET  uc.aigostar.com/v1.0/connect/authorize    -> authCode
  3. POST api.link.aliyun.com/living/account/region/get -> oaApiGatewayEndpoint
  4. POST {oaHost}/api/prd/loginbyoauth.json        -> sid (OA session)
  5. POST api-iot/account/createSessionByAuthCode    -> iotToken + refreshToken

Every IoT call after step 3 goes to the IoT gateway of the account's region,
derived from the OA host: a session created in one region does not exist in
another (error 26101).

Every request goes through AigostarCloud._request: one aiohttp session per
account (keep-alive, Home Assistant's SSL context, no cookies shared between
accounts), a total timeout, no redirects, and a bound on concurrent requests.
The request bodies are serialized here, byte for byte, because the
x-ca-signature covers their MD5.
"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
import hashlib
import hmac
import json
import logging
import math
import re
import time
from typing import Any
import urllib.parse
import uuid

import aiohttp
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from yarl import URL

from .const import (
    APP_KEY,
    APP_SECRET,
    IOT_ERR_REQUEST_REQUIRED,
    IOT_ERR_UNAUTHORIZED,
    SESSION_REGION_FALLBACK,
)

_LOGGER = logging.getLogger(__name__)

# --- Alibaba Cloud IoT Gateway ---
# Default gateway, used when the account's region cannot be derived at login.
# Every call after login must go to the gateway of the account's own region:
# AigostarCloud.login returns it as apiBaseUrl.
BASE_URL     = "https://eu-central-1.api-iot.aliyuncs.com"
IOT_GATEWAY_URL_TEMPLATE = "https://{region}.api-iot.aliyuncs.com"
# An Alibaba Cloud region id as it appears in a host name: eu-central-1, us-east-1, ap-southeast-1.
# ASCII only: in a str pattern \d would also match Arabic-Indic or fullwidth digits.
REGION_ID_RE = re.compile(r"[a-z]{2,}-[a-z]+-[0-9]+")
# What a stored IoT gateway must look like: anything else is not reused
IOT_BASE_URL_RE = re.compile(r"https://[a-z]{2,}-[a-z]+-[0-9]+\.api-iot\.aliyuncs\.com", re.ASCII)
# Hosts any request may go to: the IoT gateways, the region API, the OA gateways
ALLOWED_CLOUD_HOST_SUFFIXES = (".aliyuncs.com", ".aliyun.com")
OA_HOST_RE = re.compile(r"(?:[a-z0-9-]+\.)+aliyuncs\.com", re.ASCII)
PATH_GET     = "/thing/properties/get"
PATH_SET     = "/thing/properties/set"
PATH_TSL     = "/thing/tsl/get"
# The thing model API is documented at 1.0.2, while the property calls work at
# 1.0.0: try both, so a gateway that refuses one version still answers.
TSL_API_VERSIONS = ("1.0.2", "1.0.0")
PATH_DEVICES = "/uc/listBindingByAccount"
DEVICE_LIST_PAGE_SIZE = 100
DEVICE_LIST_MAX_PAGES = 10
PATH_CREATE_SESSION = "/account/createSessionByAuthCode"
PATH_REFRESH = "/account/checkOrRefreshSession"
CONTENT_TYPE = "application/json; charset=UTF-8"
ACCEPT       = "application/json; charset=UTF-8"

# --- Region discovery & OAuth login ---
REGION_API_HOST = "https://api.link.aliyun.com"
REGION_API_PATH = "/living/account/region/get"
OA_LOGIN_PATH   = "/api/prd/loginbyoauth.json"
OA_HOST_FALLBACK = "living-account.eu-central-1.aliyuncs.com"

# --- Aigostar User Center ---
UC_BASE      = "https://uc.aigostar.com"
UC_LOGIN     = "/v1.0/connect/token"
UC_AUTHORIZE = "/v1.0/connect/authorize"
UC_NEED_SECURITY_CODE = "UC/NEED_SECURITY_CODE"

# OAuth client credentials (from APK)
CLIENT_ID     = "C28098DEE9664BABBB9AE8E6E47505B0"
CLIENT_SECRET = "C3575D1E-7A5F-411F-920D-5C469AA53AB7"
SMARTAPP_ID   = "smartapp"

# AES key for password encryption (SHA1 signing cert + "0000" padding)
AES_KEY = "tCx8BA0yKVr+NbBChH928URAV90=0000"

# Headers required by the Android app's OkHttp interceptor
UC_APP_KEY   = "smart-android-v1"
UC_TENANT_ID = "1000"

# --- Aigostar Smart API (verification code) ---
SMART_API_BASE = "https://smartapi.aigostar.com"
PATH_SEND_CODE = "/message/v1.1/security/sendcode/anonymous"

# The client id (cuid) every installation sent before each account got its
# own. Entries created before that keep it, so the device trust the cloud
# gave it (no verification code at each login) is not lost.
LEGACY_DEVICE_ID = str(uuid.uuid5(uuid.NAMESPACE_DNS, "aigostar.homeassistant")).replace("-", "")

REQUEST_TIMEOUT_SECONDS = 15
# Requests of one account in flight at once: polls, commands and diagnostics share them
MAX_CONCURRENT_REQUESTS = 8


# =====================================================================
#  Errors
# =====================================================================

class AigostarError(Exception):
    """Base class of every error the cloud client raises."""


class AigostarConnectionError(AigostarError):
    """The cloud could not be reached or answered with a server error: try again later."""


class AigostarAuthError(AigostarError):
    """The cloud refused the account's credentials or session: sign in again."""


class NeedSecurityCodeError(AigostarError):
    """The Aigostar User Center wants an email verification code."""


class AlibabaIoTError(AigostarError):
    """Error returned by the Alibaba Cloud IoT API Gateway."""

    def __init__(self, code: int, result: Mapping[str, Any] | None = None) -> None:
        self.code = code
        self.result: dict[str, Any] = dict(result) if isinstance(result, Mapping) else {}
        message = self.result.get("message") or self.result.get("localizedMsg") or ""
        super().__init__(f"Alibaba IoT error code={code}" + (f": {message}" if message else ""))


class TslUnavailableError(AigostarError):
    """Every apiVer of /thing/tsl/get was refused; errors maps each one to its error."""

    def __init__(self, errors: dict[str, AlibabaIoTError]) -> None:
        self.errors = errors
        super().__init__(
            "; ".join(f"apiVer {api_ver}: {err}" for api_ver, err in errors.items())
        )


# =====================================================================
#  Pure helpers: signatures, encryption, hosts
# =====================================================================

def _uc_md5(text: str) -> str:
    """MD5 hex uppercase, matching SignatureUtil.md5() from the APK."""
    return hashlib.md5(text.encode("utf-8")).hexdigest().upper()


def _uc_sign_request(method: str, url: str, timestamp: str) -> str:
    """
    Compute the Signature header as the Android interceptor does.
    SignKey = AppKey + mAppsecret + timestamp + METHOD + url [+ sortedParams]
    Signature = MD5(SignKey).toUpperCase()
    """
    sorted_params = ""
    base_url = url
    if "?" in url:
        base_url, qs = url.split("?", 1)
        pairs = {}
        for part in qs.split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                pairs[k] = v
        sorted_entries = sorted(pairs.items(), key=lambda x: x[0])
        sorted_params = ",".join(f"{k}{v}" for k, v in sorted_entries)

    sign_key = UC_APP_KEY + AES_KEY + timestamp + method.upper() + base_url
    if sorted_params:
        sign_key += sorted_params
    return _uc_md5(sign_key)


def _uc_headers(method: str, url: str) -> dict[str, str]:
    """Generate AppKey/Timestamp/TenantId/Signature headers for UC API."""
    ts = str(int(time.time() * 1000))
    return {
        "AppKey": UC_APP_KEY,
        "Timestamp": ts,
        "TenantId": UC_TENANT_ID,
        "Signature": _uc_sign_request(method, url, ts),
    }


def encrypt_password(password: str) -> str:
    """Encrypt password using AES-256-CBC with zero IV (matches AigoSmart app)."""
    key = AES_KEY.encode("utf-8")
    iv = b"\x00" * 16
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(password.encode("utf-8")) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    encryptor = cipher.encryptor()
    ct = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ct).decode("ascii")


def _content_md5(body_bytes: bytes) -> str:
    return base64.b64encode(hashlib.md5(body_bytes).digest()).decode()


def _build_canonical(
    method: str, path: str, content_md5: str, date: str,
    sign_headers: dict[str, str],
    accept: str = ACCEPT,
    content_type: str = CONTENT_TYPE,
) -> str:
    sorted_keys = sorted(sign_headers.keys())
    canonical_hdrs = "\n".join(f"{k}:{sign_headers[k]}" for k in sorted_keys)
    return (
        f"{method}\n{accept}\n{content_md5}\n{content_type}\n{date}\n"
        f"{canonical_hdrs}\n{path}"
    )


def _sign(app_secret: str, canonical: str) -> str:
    mac = hmac.new(app_secret.encode(), canonical.encode(), hashlib.sha1)
    return base64.b64encode(mac.digest()).decode()


def _x_ca_headers(
    app_key: str, app_secret: str, *, resource: str, content_md5: str,
    accept: str, content_type: str,
) -> dict[str, str]:
    """Headers of a request signed for the Alibaba API gateway (HmacSHA1)."""
    timestamp_ms = str(int(time.time() * 1000))
    nonce = str(uuid.uuid4()).upper()
    date = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())
    sign_headers = {
        "x-ca-key": app_key, "x-ca-nonce": nonce, "x-ca-stage": "RELEASE",
        "x-ca-timestamp": timestamp_ms, "x-ca-version": "1",
    }
    canonical = _build_canonical(
        "POST", resource, content_md5, date, sign_headers,
        accept=accept, content_type=content_type,
    )
    headers = {
        "Content-Type": content_type, "Accept": accept,
        "Date": date,
        "X-Ca-Key": app_key, "X-Ca-Nonce": nonce,
        "X-Ca-Timestamp": timestamp_ms, "X-Ca-Stage": "RELEASE",
        "X-Ca-Version": "1",
        "X-Ca-Signature-Headers": ",".join(sorted(sign_headers)),
        "X-Ca-Signature-Method": "HmacSHA1",
        "X-Ca-Signature": _sign(app_secret, canonical),
    }
    if content_md5:
        headers["Content-MD5"] = content_md5
    return headers


def iot_base_url_for_oa_host(oa_host: str) -> str:
    """Map an OA gateway host to the IoT gateway of the same region.

    "living-account.us-east-1.aliyuncs.com" -> "https://us-east-1.api-iot.aliyuncs.com"

    Only the region id is taken from the host, so the result is always an
    Alibaba IoT gateway. BASE_URL (eu-central-1) when no region id is found.
    """
    host = str(oa_host or "").strip().lower()
    for part in host.split("."):
        if REGION_ID_RE.fullmatch(part):
            return IOT_GATEWAY_URL_TEMPLATE.format(region=part)
    _LOGGER.warning(
        "Could not derive the IoT region from OA host %r: using %s", oa_host, BASE_URL,
    )
    return BASE_URL


def is_valid_iot_base_url(base_url: Any) -> bool:
    """True for an Alibaba IoT gateway URL such as https://us-east-1.api-iot.aliyuncs.com."""
    return isinstance(base_url, str) and IOT_BASE_URL_RE.fullmatch(base_url) is not None


def normalize_oa_host(oa_host: Any) -> str | None:
    """The OA gateway host of a region answer, or None when it is not an Alibaba host.

    A scheme, a port or surrounding blanks are tolerated; a path, a user or a
    host outside aliyuncs.com is not: the OAuth code would be sent to it.
    """
    text = str(oa_host or "").strip()
    if not text:
        return None
    parts = urllib.parse.urlsplit(text if "//" in text else f"//{text}")
    try:
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        return None
    if parts.username or parts.password or parts.path not in ("", "/") or parts.query:
        return None
    if parts.scheme not in ("", "https") or OA_HOST_RE.fullmatch(host) is None:
        return None
    if host.startswith("oss-") or ".oss-" in host:
        return None
    return host


def _allowed_cloud_url(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (
        host in ("uc.aigostar.com", "smartapi.aigostar.com")
        or host.endswith(ALLOWED_CLOUD_HOST_SUFFIXES)
    )


def _decode_json(raw: bytes) -> Any:
    """The JSON value of a body, or None when it is empty or not JSON."""
    if not raw or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _response_code(value: Any) -> int:
    """The gateway's code as an int (it may come as "200"); -1 when there is none."""
    if isinstance(value, bool):
        return -1
    if isinstance(value, int):
        return value
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return -1
    return int(number) if math.isfinite(number) and number.is_integer() else -1


def _gateway_error(status: int, headers: Mapping[str, str]) -> dict[str, Any]:
    """What the API gateway says about a request it refused before the backend saw it."""
    error = {
        "code": status,
        "message": headers.get("X-Ca-Error-Message") or f"HTTP {status}",
        "errorCode": headers.get("X-Ca-Error-Code"),
        "requestId": headers.get("X-Ca-Request-Id"),
    }
    return {key: value for key, value in error.items() if value is not None}


def _fields(value: Any) -> str:
    """The field names of an answer, for an error message that leaks no value."""
    return ", ".join(sorted(map(str, value))) if isinstance(value, Mapping) else type(value).__name__


def _session_from(result: Mapping[str, Any], what: str, error: type[AigostarError]) -> dict:
    data = result.get("data")
    if not isinstance(data, Mapping):
        raise error(f"{what}: the answer carries no session (fields: {_fields(result)})")
    token = data.get("iotToken")
    if not isinstance(token, str) or not token.strip():
        raise error(f"{what}: no iotToken in the answer (fields: {_fields(data)})")
    return dict(data)


def _account(email: str) -> tuple[str, str]:
    """(account_type, username) as the User Center wants them."""
    username = str(email or "").strip()
    return ("email" if "@" in username else "phone_number"), username


# =====================================================================
#  Client
# =====================================================================

class AigostarCloud:
    """The Aigostar / Alibaba Cloud IoT API of one account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        device_id: str = LEGACY_DEVICE_ID,
        app_key: str = APP_KEY,
        app_secret: str = APP_SECRET,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self._session = session
        self.device_id = device_id
        self._app_key = app_key
        self._app_secret = app_secret
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._limit = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    async def async_close(self) -> None:
        """Close the HTTP session (once the account's entry is unloaded)."""
        await self._session.close()

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        data: bytes | None = None,
    ) -> tuple[int, Mapping[str, str], bytes]:
        """Send one request: (HTTP status, headers, body). Network failures raise AigostarConnectionError."""
        if not _allowed_cloud_url(url):
            raise AigostarError(f"Refusing to send a request to {urllib.parse.urlsplit(url).hostname!r}")
        host = urllib.parse.urlsplit(url).hostname
        async with self._limit:
            try:
                # encoded=True: the URL goes out exactly as it was signed
                async with self._session.request(
                    method,
                    URL(url, encoded=True),
                    data=data,
                    headers=dict(headers),
                    timeout=self._timeout,
                    allow_redirects=False,
                ) as resp:
                    raw = await resp.read()
                    status, resp_headers = resp.status, resp.headers
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                detail = str(exc) or type(exc).__name__
                raise AigostarConnectionError(f"{host}: {detail}") from exc
        if 300 <= status < 400:
            raise AigostarConnectionError(f"{host}: unexpected redirect (HTTP {status})")
        return status, resp_headers, raw

    async def _call(
        self,
        path: str,
        params: dict,
        iot_token: str | None,
        *,
        api_ver: str = "1.0.0",
        base_url: str | None = None,
    ) -> dict:
        """One signed call to an Alibaba API gateway; its answer when the code is 200."""
        if (
            base_url is not None
            and base_url != REGION_API_HOST
            and not is_valid_iot_base_url(base_url)
        ):
            raise AigostarError(f"Refusing invalid IoT gateway URL: {base_url!r}")
        body_dict: dict[str, Any] = {
            "id": str(uuid.uuid4()).upper(),
            "version": "1.0.0",
            "params": params,
            "request": {
                "language": "en-US",
                "appKey": self._app_key,
                "apiVer": api_ver,
            },
        }
        if iot_token:
            body_dict["request"]["iotToken"] = iot_token

        body_bytes = json.dumps(body_dict, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers = _x_ca_headers(
            self._app_key, self._app_secret,
            resource=path, content_md5=_content_md5(body_bytes),
            accept=ACCEPT, content_type=CONTENT_TYPE,
        )
        status, resp_headers, raw = await self._request(
            "POST", (base_url or BASE_URL) + path, headers=headers, data=body_bytes,
        )
        result = _decode_json(raw)
        if not isinstance(result, dict):
            if status >= 500 or status == 429:
                raise AigostarConnectionError(f"{path}: HTTP {status}")
            if status != 200:
                raise AlibabaIoTError(status, _gateway_error(status, resp_headers))
            raise AigostarError(f"{path}: the answer is not a JSON object")
        code = _response_code(result.get("code"))
        if status != 200 or code != 200:
            if code in (200, -1) and status != 200:
                code = status
                result = {**_gateway_error(status, resp_headers), **result, "code": status}
            raise AlibabaIoTError(code, result)
        return result

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------

    async def _uc_login(self, email: str, password: str, security_code: str = "") -> dict:
        """POST v1.0/connect/token -> {access_token, refresh_token, user_id}."""
        account_type, username = _account(email)
        form_params = {
            "account_type": account_type,
            "username": username,
            "password": encrypt_password(password),
            "grant_type": "password",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "cuid": self.device_id,
        }
        if security_code:
            form_params["security_code"] = security_code

        login_url = UC_BASE + UC_LOGIN
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        headers.update(_uc_headers("POST", login_url))
        status, _, raw = await self._request(
            "POST", login_url, headers=headers,
            data=urllib.parse.urlencode(form_params).encode("utf-8"),
        )
        result = _decode_json(raw)
        if status >= 500 or status == 429:
            raise AigostarConnectionError(f"Login server error: HTTP {status}")
        if isinstance(result, dict) and result.get("code") == UC_NEED_SECURITY_CODE:
            raise NeedSecurityCodeError(str(result.get("message") or "Security code required"))
        if status != 200:
            if not isinstance(result, dict):
                raise AigostarError(f"Login failed: HTTP {status}")
            msg = (
                result.get("error_description") or result.get("message")
                or result.get("error") or f"HTTP {status}"
            )
            raise AigostarAuthError(f"Login failed: {msg}")
        if not isinstance(result, dict) or not result.get("access_token"):
            raise AigostarAuthError(f"Login failed: no access_token (fields: {_fields(result)})")
        return result

    async def _uc_authorize(self, access_token: str) -> str:
        """GET v1.0/connect/authorize -> authorization code."""
        params = urllib.parse.urlencode({
            "response_type": "code",
            "client_id": SMARTAPP_ID,
            "redirect_uri": "none",
            "scope": "openid profile",
            "response_mode": "json",
        })
        authorize_url = UC_BASE + UC_AUTHORIZE + "?" + params
        headers = {"Authorization": f"Bearer {access_token}"}
        headers.update(_uc_headers("GET", authorize_url))
        status, _, raw = await self._request("GET", authorize_url, headers=headers)
        if status >= 500 or status == 429:
            raise AigostarConnectionError(f"Authorize failed: HTTP {status}")
        result = _decode_json(raw)
        code = result.get("code") if isinstance(result, dict) else None
        if status != 200 or not isinstance(code, str) or not code:
            raise AigostarError(f"Authorize failed: HTTP {status} (fields: {_fields(result)})")
        return code

    async def _resolve_oa_host(self, auth_code: str) -> str | None:
        """Query the region API for the OA host of the account's region; None when it gives none."""
        try:
            result = await self._call(
                REGION_API_PATH,
                {"type": "THIRD_AUTHCODE", "authCode": auth_code},
                None, api_ver="1.0.2", base_url=REGION_API_HOST,
            )
        except AigostarError as exc:
            _LOGGER.warning("Region discovery failed: %s", exc)
            return None
        data = result.get("data")
        data = data if isinstance(data, Mapping) else {}
        # Not used: the gateway is derived from the OA host. Logged so that a
        # report from outside eu-central-1 can confirm or correct that mapping.
        # Only these two fields: the answer may identify the account.
        _LOGGER.debug(
            "Region discovery: regionId=%r, apiGatewayEndpoint=%r",
            data.get("regionId"), data.get("apiGatewayEndpoint"),
        )
        raw_host = data.get("oaApiGatewayEndpoint")
        if not raw_host:
            return None
        oa_host = normalize_oa_host(raw_host)
        if oa_host is None:
            _LOGGER.warning("Region discovery: ignoring an OA host outside aliyuncs.com: %r", raw_host)
            return None
        _LOGGER.info("Region discovery: OA host = %s", oa_host)
        return oa_host

    async def _oa_login(self, auth_code: str, oa_host: str) -> str:
        """POST loginbyoauth on the OA gateway -> sid (OA session ID)."""
        content_type_form = "application/x-www-form-urlencoded; charset=UTF-8"
        oauth_map = {
            "oauthPlateform": 23,
            "accessToken": None,
            "openId": None,
            "oauthAppKey": self._app_key,
            "tokenType": None,
            "authCode": auth_code,
            "userData": None,
        }
        form_params = {
            "loginByOauthRequest": json.dumps(oauth_map, separators=(",", ":"), ensure_ascii=False),
        }
        resource = OA_LOGIN_PATH + "?" + "&".join(f"{k}={v}" for k, v in sorted(form_params.items()))
        headers = _x_ca_headers(
            self._app_key, self._app_secret,
            resource=resource, content_md5="",
            accept=ACCEPT, content_type=content_type_form,
        )
        status, _, raw = await self._request(
            "POST", f"https://{oa_host}{OA_LOGIN_PATH}", headers=headers,
            data=urllib.parse.urlencode(form_params).encode("utf-8"),
        )
        if status >= 500 or status == 429:
            raise AigostarConnectionError(f"OA login failed: HTTP {status}")
        result = _decode_json(raw)
        data = result.get("data") if isinstance(result, dict) else None
        data = data if isinstance(data, Mapping) else {}
        inner = data.get("data")
        login_data = inner.get("loginSuccessResult") if isinstance(inner, Mapping) else None
        sid = login_data.get("sid") if isinstance(login_data, Mapping) else None
        if status != 200 or not isinstance(sid, str) or not sid:
            raise AigostarError(
                f"OA login failed: HTTP {status}, code={data.get('code', '?')}, "
                f"message={data.get('message', '')}"
            )
        return sid

    async def _create_session(self, sid: str, base_url: str | None) -> dict:
        """Exchange the OA session ID for an iotToken on the account's IoT gateway."""
        result = await self._call(
            PATH_CREATE_SESSION,
            {"request": {"authCode": sid, "appKey": self._app_key, "accountType": "OA_SESSION"}},
            None, api_ver="1.0.4", base_url=base_url,
        )
        return _session_from(result, "createSession", AigostarError)

    async def login(self, email: str, password: str, security_code: str = "") -> dict:
        """
        Full login: email + password -> iotToken.
        Returns iotToken, refreshToken, identityId, iotTokenExpire, plus
        apiBaseUrl: the IoT gateway of the account's region, which every later
        call must use. When region discovery fails the session is created on
        the eu-central-1 fallback and also carries SESSION_REGION_FALLBACK: True.
        Raises NeedSecurityCodeError if email verification is required.
        """
        login_info = await self._uc_login(email, password, security_code)
        _LOGGER.info("Aigostar login OK")
        auth_code = await self._uc_authorize(login_info["access_token"])

        oa_host = await self._resolve_oa_host(auth_code)
        region_fallback = oa_host is None
        if region_fallback:
            _LOGGER.warning(
                "Region discovery gave no OA host: using %s", OA_HOST_FALLBACK,
            )
            oa_host = OA_HOST_FALLBACK
        base_url = iot_base_url_for_oa_host(oa_host)
        _LOGGER.info("Aigostar IoT gateway for this account: %s", base_url)

        sid = await self._oa_login(auth_code, oa_host)
        session = await self._create_session(sid, base_url)
        session["apiBaseUrl"] = base_url
        if region_fallback:
            session[SESSION_REGION_FALLBACK] = True
        _LOGGER.info("Aigostar iotToken obtained (expires in %ss)", session.get("iotTokenExpire", "?"))
        return session

    async def send_verification_code(self, email: str) -> dict:
        """Send a verification code to the account's address for LoginSecurity."""
        account_type, username = _account(email)
        body = {
            "send_to": username,
            "account_type": account_type,
            "action": "LoginSecurity",
            "re_send_count": 0,
            "captcha_token": "",
        }
        url = SMART_API_BASE + PATH_SEND_CODE
        headers = {"Content-Type": "application/json; charset=UTF-8"}
        headers.update(_uc_headers("POST", url))
        status, _, raw = await self._request(
            "POST", url, headers=headers,
            data=json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
        )
        result = _decode_json(raw)
        if status == 200:
            _LOGGER.info("Verification code sent")
            return result if isinstance(result, dict) else {"ok": True}
        if isinstance(result, dict) and result.get("code") == "SENDCODE_INTERVAL_IS_TOO_SHORT":
            _LOGGER.debug("Verification code already sent, waiting 60s")
            return {"ok": True, "already_sent": True}
        if status >= 500 or status == 429:
            raise AigostarConnectionError(f"SmartAPI HTTP {status}")
        code = result.get("code") if isinstance(result, dict) else None
        message = result.get("message") if isinstance(result, dict) else None
        raise AigostarError(f"SmartAPI HTTP {status}: code={code}, message={message}")

    # ------------------------------------------------------------------
    # Session and devices
    # ------------------------------------------------------------------

    async def refresh_session(
        self, refresh_token: str, identity_id: str, *, base_url: str | None = None,
    ) -> dict:
        """Renew the iotToken using the refreshToken."""
        # Like createSessionByAuthCode, checkOrRefreshSession wants its params
        # wrapped in a "request" object that carries the appKey: sent flat, the
        # gateway answers code 20050.
        result = await self._call(
            PATH_REFRESH,
            {"request": {
                "refreshToken": refresh_token,
                "identityId": identity_id,
                "appKey": self._app_key,
            }},
            None, api_ver="1.0.4", base_url=base_url,
        )
        data = _session_from(result, "Token refresh", AigostarAuthError)
        _LOGGER.info("Aigostar iotToken refreshed (expires in %ss)", data.get("iotTokenExpire", "?"))
        return data

    async def list_devices(self, iot_token: str, *, base_url: str | None = None) -> list[dict]:
        """List every device bound to the account, page after page."""
        devices: list[dict] = []
        seen: set[Any] = set()
        for page in range(1, DEVICE_LIST_MAX_PAGES + 1):
            result = await self._call(
                PATH_DEVICES,
                {"pageNo": page, "pageSize": DEVICE_LIST_PAGE_SIZE},
                iot_token, api_ver="1.0.8", base_url=base_url,
            )
            data = result.get("data")
            batch = data.get("data") if isinstance(data, Mapping) else None
            if not isinstance(batch, list) or not batch:
                break
            new = [
                dev for dev in batch
                if isinstance(dev, dict) and dev.get("iotId") not in seen
            ]
            if not new:
                break  # the same page again: the gateway ignores pageNo
            seen.update(dev.get("iotId") for dev in new)
            devices.extend(new)
            total = _response_code(data.get("total"))
            if total >= 0:
                if len(devices) >= total:
                    break
            elif len(batch) < DEVICE_LIST_PAGE_SIZE:
                break
        else:
            _LOGGER.warning(
                "Aigostar: the account lists more than %d devices, only those are used",
                len(devices),
            )
        return devices

    async def get_properties(
        self, iot_id: str, iot_token: str, *, base_url: str | None = None,
    ) -> dict[str, Any]:
        """Fetch the cached TSL properties of one device."""
        result = await self._call(PATH_GET, {"iotId": iot_id}, iot_token, base_url=base_url)
        data = result.get("data")
        if not isinstance(data, Mapping):
            return {}
        return {k: v["value"] for k, v in data.items() if isinstance(v, Mapping) and "value" in v}

    async def set_properties(
        self, iot_id: str, items: dict[str, Any], iot_token: str, *, base_url: str | None = None,
    ) -> None:
        """Send TSL property updates to a physical device."""
        await self._call(PATH_SET, {"iotId": iot_id, "items": items}, iot_token, base_url=base_url)
        _LOGGER.debug("SET OK [%s]: %s", iot_id, items)

    async def get_tsl(
        self, iot_id: str, iot_token: str, *, base_url: str | None = None,
    ) -> tuple[str, Any]:
        """Fetch the thing model (TSL) of a device's product: (apiVer that answered, TSL).

        The TSL lists every property identifier with its type and range: it is what
        is needed to support a device the integration does not know yet. The cloud
        may return it as a JSON string; it is decoded when it is one. When every
        apiVer is refused, TslUnavailableError carries the error of each.
        """
        errors: dict[str, AlibabaIoTError] = {}
        for api_ver in TSL_API_VERSIONS:
            try:
                result = await self._call(
                    PATH_TSL, {"iotId": iot_id}, iot_token, api_ver=api_ver, base_url=base_url,
                )
            except AlibabaIoTError as exc:
                if exc.code in (IOT_ERR_UNAUTHORIZED, IOT_ERR_REQUEST_REQUIRED):
                    raise  # the caller renews the token and asks again
                errors[api_ver] = exc
                continue
            data = result.get("data")
            if isinstance(data, str):
                decoded = _decode_json(data.encode("utf-8"))
                if decoded is not None:
                    data = decoded
            return api_ver, data
        raise TslUnavailableError(errors)
