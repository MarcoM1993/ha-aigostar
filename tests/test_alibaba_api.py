"""Direct unit tests for AigostarCloud cryptography, signatures, HTTP parsing, and pagination."""
from __future__ import annotations

import base64
import json
import unittest
import urllib.parse

import aiohttp
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from tests.ha_stubs import install_ha_stubs

install_ha_stubs()

from custom_components.aigostar.alibaba_api import (  # noqa: E402
    AES_KEY,
    AigostarAuthError,
    AigostarCloud,
    AigostarConnectionError,
    AigostarError,
    AlibabaIoTError,
    NeedSecurityCodeError,
    _build_canonical,
    _content_md5,
    _sign,
    _uc_sign_request,
    encrypt_password,
)


class _FakeResp:
    def __init__(
        self,
        status: int = 200,
        body: bytes | dict | str = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self.headers = headers or {}
        if isinstance(body, dict):
            self._raw = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            self._raw = body.encode("utf-8")
        else:
            self._raw = body

    async def __aenter__(self) -> _FakeResp:
        return self

    async def __aexit__(self, *exc_info) -> None:
        return None

    async def read(self) -> bytes:
        return self._raw


class _QueueSession:
    def __init__(self, responses: list[_FakeResp | Exception]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, *, data=None, headers=None, timeout=None, allow_redirects=True):
        self.calls.append(
            {
                "method": method,
                "url": str(url),
                "data": data,
                "headers": dict(headers or {}),
                "allow_redirects": allow_redirects,
            }
        )
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        pass


class TestCryptoAndSignatures(unittest.TestCase):
    def test_encrypt_password_aes_256_cbc_roundtrip_and_determinism(self) -> None:
        ct_b64 = encrypt_password("MySecretPw!123")
        ct = base64.b64decode(ct_b64)
        self.assertEqual(len(ct) % 16, 0)
        # Deterministic with zero IV, and decrypts back cleanly with AES_KEY
        self.assertEqual(ct_b64, encrypt_password("MySecretPw!123"))

        cipher = Cipher(algorithms.AES(AES_KEY.encode("utf-8")), modes.CBC(b"\x00" * 16))
        decryptor = cipher.decryptor()
        padded = decryptor.update(ct) + decryptor.finalize()
        unpadder = sym_padding.PKCS7(128).unpadder()
        plain = unpadder.update(padded) + unpadder.finalize()
        self.assertEqual(plain.decode("utf-8"), "MySecretPw!123")

    def test_uc_signature_sorts_query_parameters(self) -> None:
        sig_a = _uc_sign_request(
            "GET", "https://uc.aigostar.com/v1.0/connect/authorize?b=2&a=1", "1700000000000"
        )
        sig_b = _uc_sign_request(
            "GET", "https://uc.aigostar.com/v1.0/connect/authorize?a=1&b=2", "1700000000000"
        )
        self.assertEqual(sig_a, sig_b)
        self.assertEqual(len(sig_a), 32)
        self.assertEqual(sig_a, sig_a.upper())


class TestAigostarCloudProtocol(unittest.IsolatedAsyncioTestCase):
    async def test_x_ca_signature_and_string_200_code_handling(self) -> None:
        sess = _QueueSession(
            [_FakeResp(200, {"code": "200", "data": {"Switch": {"value": 1}}})]
        )
        cloud = AigostarCloud(sess, app_key="appk", app_secret="apps")  # type: ignore[arg-type]
        props = await cloud.get_properties("dev1", "tok1")
        self.assertEqual(props, {"Switch": 1})

        call = sess.calls[0]
        self.assertIs(call["allow_redirects"], False)
        hdrs = call["headers"]
        self.assertEqual(hdrs["Content-MD5"], _content_md5(call["data"]))
        sign_hdrs = {
            "x-ca-key": hdrs["X-Ca-Key"],
            "x-ca-nonce": hdrs["X-Ca-Nonce"],
            "x-ca-stage": hdrs["X-Ca-Stage"],
            "x-ca-timestamp": hdrs["X-Ca-Timestamp"],
            "x-ca-version": hdrs["X-Ca-Version"],
        }
        expected_canonical = _build_canonical(
            "POST", "/thing/properties/get", hdrs["Content-MD5"], hdrs["Date"], sign_hdrs
        )
        self.assertEqual(hdrs["X-Ca-Signature"], _sign("apps", expected_canonical))

    async def test_gateway_x_ca_error_headers_and_http_error_with_code_200(self) -> None:
        sess = _QueueSession(
            [
                # Empty body gateway edge rejection with X-Ca-Error-* headers
                _FakeResp(
                    400,
                    b"",
                    headers={
                        "X-Ca-Error-Code": "I400TS",
                        "X-Ca-Error-Message": "Invalid Timestamp",
                        "X-Ca-Request-Id": "REQ-123",
                    },
                ),
                # HTTP 502 whose JSON body happens to contain "code": 200 must NOT succeed
                _FakeResp(502, {"code": 200, "data": {}}),
                # Non-dict JSON response
                _FakeResp(200, "[]"),
                # Redirect is rejected as connection error
                _FakeResp(302, b"", headers={"Location": "http://evil.example"}),
                # aiohttp network error becomes AigostarConnectionError
                aiohttp.ClientConnectionError("reset by peer"),
            ]
        )
        cloud = AigostarCloud(sess, app_key="k", app_secret="s")  # type: ignore[arg-type]

        with self.assertRaises(AlibabaIoTError) as ctx1:
            await cloud.get_properties("d", "tok")
        self.assertEqual(ctx1.exception.code, 400)
        self.assertIn("Invalid Timestamp", str(ctx1.exception))
        self.assertEqual(ctx1.exception.result["errorCode"], "I400TS")
        self.assertEqual(ctx1.exception.result["requestId"], "REQ-123")

        with self.assertRaises(AlibabaIoTError) as ctx2:
            await cloud.get_properties("d", "tok")
        self.assertEqual(ctx2.exception.code, 502)

        with self.assertRaises(AigostarError):
            await cloud.get_properties("d", "tok")

        with self.assertRaises(AigostarConnectionError):
            await cloud.get_properties("d", "tok")

        with self.assertRaises(AigostarConnectionError):
            await cloud.get_properties("d", "tok")

    async def test_full_5_step_login_and_uc_error_branches(self) -> None:
        sess = _QueueSession(
            [
                # 1. UC login -> NeedSecurityCodeError
                _FakeResp(400, {"code": "UC/NEED_SECURITY_CODE", "message": "Enter code"}),
                # 2. Send code -> already sent interval handling
                _FakeResp(400, {"code": "SENDCODE_INTERVAL_IS_TOO_SHORT"}),
                # 3. UC login wrong password -> AigostarAuthError
                _FakeResp(401, {"error_description": "Bad password"}),
                # 4. Full 5-step login success
                _FakeResp(200, {"access_token": "uc_tok", "user_id": "u1"}),
                _FakeResp(200, {"code": "oauth_code_1"}),
                _FakeResp(
                    200,
                    {
                        "code": 200,
                        "data": {"oaApiGatewayEndpoint": "living-account.eu-central-1.aliyuncs.com"},
                    },
                ),
                _FakeResp(
                    200,
                    {"data": {"code": 1, "data": {"loginSuccessResult": {"sid": "oa_sid_1"}}}},
                ),
                _FakeResp(
                    200,
                    {
                        "code": 200,
                        "data": {
                            "iotToken": "iot_1",
                            "refreshToken": "ref_1",
                            "identityId": "ident_1",
                            "iotTokenExpire": 7200,
                        },
                    },
                ),
            ]
        )
        cloud = AigostarCloud(sess, device_id="custom_cuid", app_key="k", app_secret="s")  # type: ignore[arg-type]

        with self.assertRaises(NeedSecurityCodeError):
            await cloud.login("u@example.com", "pw")

        code_res = await cloud.send_verification_code("u@example.com")
        self.assertTrue(code_res["already_sent"])

        with self.assertRaises(AigostarAuthError):
            await cloud.login("u@example.com", "wrong")

        session = await cloud.login("u@example.com", "pw", "123456")
        self.assertEqual(session["iotToken"], "iot_1")
        self.assertEqual(session["apiBaseUrl"], "https://eu-central-1.api-iot.aliyuncs.com")

        # Verify custom per-entry cuid was sent on the UC login form
        uc_call = sess.calls[3]
        parsed_form = dict(urllib.parse.parse_qsl(uc_call["data"].decode("utf-8")))
        self.assertEqual(parsed_form["cuid"], "custom_cuid")
        self.assertEqual(parsed_form["security_code"], "123456")

    async def test_list_devices_paginates_across_multiple_pages(self) -> None:
        page1 = [{"iotId": f"dev_{i}"} for i in range(100)]
        page2 = [{"iotId": f"dev_{i}"} for i in range(100, 135)]
        sess = _QueueSession(
            [
                _FakeResp(200, {"code": 200, "data": {"total": 135, "data": page1}}),
                _FakeResp(200, {"code": 200, "data": {"total": 135, "data": page2}}),
            ]
        )
        cloud = AigostarCloud(sess, app_key="k", app_secret="s")  # type: ignore[arg-type]
        devices = await cloud.list_devices("tok")
        self.assertEqual(len(devices), 135)
        self.assertEqual(len(sess.calls), 2)
        b1 = json.loads(sess.calls[0]["data"].decode())
        b2 = json.loads(sess.calls[1]["data"].decode())
        self.assertEqual(b1["params"]["pageNo"], 1)
        self.assertEqual(b2["params"]["pageNo"], 2)


if __name__ == "__main__":
    unittest.main()
