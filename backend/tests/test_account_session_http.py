import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from threading import Barrier

import fakeredis
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils
from fastapi.testclient import TestClient
from test_email_auth import MemoryAccounts

from wanwan.main import create_app
from wanwan.modules.accounts.device_proof import DevicePublicKey, VerifiedDeviceProof
from wanwan.modules.accounts.email_auth import (
    EmailAuthService,
    EmailCredential,
    SessionAccountProfile,
)
from wanwan.modules.accounts.email_code_api import EmailCodeEndpoint
from wanwan.modules.accounts.email_code_limits import RedisEmailCodeLimiter
from wanwan.modules.accounts.email_verification import EmailVerificationService
from wanwan.modules.accounts.session_api import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    AccountSessionEndpoint,
)
from wanwan.modules.accounts.sessions import (
    AccountSessionError,
    RedisAccountSessions,
    epoch_ms,
)
from wanwan.modules.accounts.verification_repository import RedisVerificationStore

ORIGIN = "https://testserver"
HEADERS = {
    "Origin": ORIGIN,
    "X-OpenMusic-Request": "1",
    "Content-Type": "application/json",
}


def encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def sign(
    key, path: str, body: bytes, sid: str = "login", method: str = "POST"
) -> dict[str, str]:
    jwk = key.public_key().public_numbers()
    proof = {"v": 1, "sid": sid, "ts": epoch_ms(), "nonce": token_urlsafe(24)}
    message = "\n".join(
        (
            "openmusic-device-v1",
            sid,
            method,
            path,
            encode(sha256(body).digest()),
            str(proof["ts"]),
            proof["nonce"],
        )
    )
    r, s = utils.decode_dss_signature(
        key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))
    )
    proof["sig"] = encode(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    if sid == "login":
        proof["key"] = {
            "kty": "EC",
            "crv": "P-256",
            "x": encode(jwk.x.to_bytes(32, "big")),
            "y": encode(jwk.y.to_bytes(32, "big")),
        }
    return {**HEADERS, "X-OpenMusic-Device": encode(json.dumps(proof).encode())}


@pytest.fixture
def isolated_app(tmp_path: Path):
    snapshot = tmp_path / "selection.json"
    snapshot.write_text(
        '{"songs":[{"source":"netease","id":"test","name":"Demo","artist":"","album":"","pic":"","duration":null}]}',
        encoding="utf-8",
    )
    redis = fakeredis.FakeRedis()
    secret = b"x" * 32
    repository = MemoryAccounts()
    codes = {}

    def deliver(recipient: str, _subject: str, body: str) -> None:
        codes[recipient] = re.search(r"[0-9]{6}", body)[0]

    def profile(account_id: str) -> SessionAccountProfile | None:
        for record in repository.records.values():
            if record.account.id == account_id:
                return SessionAccountProfile(record.account, True, ())
        return None

    def update_nickname(
        account_id: str,
        nickname: str,
        generation: int,
        initialize_only: bool,
    ) -> SessionAccountProfile | None:
        for email, record in repository.records.items():
            if record.account.id != account_id:
                continue
            if record.account.session_generation != generation:
                return None
            if initialize_only and record.account.nickname:
                return SessionAccountProfile(record.account, True, ())
            repository.records[email] = EmailCredential(
                replace(record.account, nickname=nickname), record.password
            )
            return SessionAccountProfile(repository.records[email].account, True, ())
        return None

    verification = EmailVerificationService(
        RedisVerificationStore(redis), secret, deliver
    )
    limiter = RedisEmailCodeLimiter(redis, secret)
    accounts = EmailAuthService(repository, verification)
    sessions = RedisAccountSessions(redis)

    def accepted_challenge(_token, _source):
        return None

    app = create_app(
        snapshot,
        email_code_endpoint=EmailCodeEndpoint(
            ORIGIN, limiter.reserve, accepted_challenge, accounts.request_code
        ),
        account_session_endpoint=AccountSessionEndpoint(
            ORIGIN,
            "fixture-site-key",
            accounts,
            sessions,
            profile,
            limiter.reserve_account,
            accepted_challenge,
            False,
            update_nickname,
        ),
    )
    return app, codes


def register(browser: TestClient, codes: dict, email: str, key) -> dict:
    assert (
        browser.post(
            "/api/auth/email/code", headers=HEADERS, json={"email": email}
        ).status_code
        == 200
    )
    path = "/api/auth/email/register"
    body = json.dumps(
        {"email": email, "password": "Fixture-password", "code": codes[email]}
    ).encode()
    headers = sign(key, path, body)
    result = browser.post(path, headers=headers, content=body)
    assert result.status_code == 201
    assert all(
        "HttpOnly" in cookie and "Secure" in cookie
        for cookie in result.headers.get_list("Set-Cookie")
    )
    assert (
        browser.post(path, headers=headers, content=body).json()["code"]
        == "ACCOUNT_DEVICE_PROOF_REPLAY"
    )
    return result.json()


def test_bootstrap_returns_only_the_device_account_room_identity(isolated_app) -> None:
    app, codes = isolated_app
    path = "/api/session/bootstrap"
    client = TestClient(app, base_url=ORIGIN, client=("192.0.2.14", 2040))
    with client:
        assert client.post(path, headers=HEADERS, json={}).json() == {
            "authenticated": False,
            "loginRequired": True,
        }
        key = ec.generate_private_key(ec.SECP256R1())
        result = register(client, codes, "bootstrap@qq.com", key)
        other_origin = {**HEADERS, "Origin": "https://different.invalid"}
        assert client.post(path, headers=other_origin, json={}).status_code == 403
        response = client.post(path, headers=HEADERS, json={"deviceId": "forged"})
        assert response.json() == {
            "authenticated": True,
            "loginRequired": False,
            "clientId": result["account"]["roomUserId"],
        }
        assert response.headers["Cache-Control"] == "no-store, private"
        assert "Set-Cookie" not in response.headers
        assert (
            client.post("/api/auth/logout", headers=HEADERS, json={}).status_code == 200
        )
        assert client.post(path, headers=HEADERS, json={}).json()["loginRequired"]


def test_two_devices_register_refresh_logout_and_login(isolated_app) -> None:
    app, codes = isolated_app
    key_a = ec.generate_private_key(ec.SECP256R1())
    key_b = ec.generate_private_key(ec.SECP256R1())
    with (
        TestClient(app, base_url=ORIGIN, client=("192.0.2.12", 2040)) as a,
        TestClient(app, base_url=ORIGIN, client=("192.0.2.13", 2040)) as b,
    ):
        alice = register(a, codes, "alice@qq.com", key_a)
        bob = register(b, codes, "bob@qq.com", key_b)
        assert (
            a.get("/api/auth/session").json()["account"]["id"] == alice["account"]["id"]
        )
        assert (
            b.get("/api/auth/session").json()["account"]["id"] == bob["account"]["id"]
        )
        sid = alice["session"]["sessionId"]
        refresh = "/api/auth/refresh"
        original_refresh = a.cookies.get(REFRESH_COOKIE)
        denied = a.post(refresh, headers=sign(key_b, refresh, b"", sid))
        assert denied.status_code == 401 and not denied.headers.get_list("Set-Cookie")
        headers = sign(key_a, refresh, b"", sid)
        assert (
            a.post(refresh, headers=headers).json()["account"]["id"]
            == alice["account"]["id"]
        )
        assert a.cookies.get(REFRESH_COOKIE) != original_refresh
        assert (
            a.post(refresh, headers=headers).json()["code"]
            == "ACCOUNT_DEVICE_PROOF_REPLAY"
        )
        stale = a.post(
            refresh,
            headers={
                **sign(key_a, refresh, b"", sid),
                "Cookie": f"{REFRESH_COOKIE}={original_refresh}",
            },
        )
        assert stale.status_code == 401 and not stale.headers.get_list("Set-Cookie")

        access = a.cookies.get(ACCESS_COOKIE)
        assert a.post("/api/auth/logout", headers=HEADERS).json() == {"ok": True}
        assert not a.get(
            "/api/auth/session", headers={"Cookie": f"{ACCESS_COOKIE}={access}"}
        ).json()["authenticated"]
        assert b.get("/api/auth/session").json()["authenticated"]
        path = "/api/auth/email/login"
        body = json.dumps(
            {"email": "alice@qq.com", "password": "Fixture-password"}
        ).encode()
        result = a.post(path, headers=sign(key_a, path, body), content=body)
        assert (
            result.status_code == 200 and result.json()["session"]["sessionId"] != sid
        )


def test_two_parallel_refreshes_have_one_winner() -> None:
    redis = fakeredis.FakeRedis()
    sessions = RedisAccountSessions(redis)
    key = DevicePublicKey("x", "y")
    first = sessions.issue("fixture-account", key)
    barrier = Barrier(2, timeout=5)

    def renew() -> bool:
        barrier.wait()
        try:
            sessions.rotate(
                first.session,
                first.refresh,
                VerifiedDeviceProof(key, token_urlsafe(24), epoch_ms()),
            )
        except AccountSessionError as error:
            assert error.code == "ACCOUNT_REFRESH_INVALID"
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        contenders = [executor.submit(renew) for _ in range(2)]
        assert sorted(job.result(timeout=7) for job in contenders) == [False, True]
    assert sessions.inspect(first.access) is None
    assert sessions.inspect(first.refresh, refresh=True) is None


def test_nickname_update_is_signed_initializable_and_bounded(isolated_app) -> None:
    app, codes = isolated_app
    key = ec.generate_private_key(ec.SECP256R1())
    with TestClient(app, base_url=ORIGIN, client=("192.0.2.14", 2040)) as browser:
        registered = register(browser, codes, "nickname@qq.com", key)
        session_id = registered["session"]["sessionId"]
        path = "/api/auth/nickname"
        body = json.dumps({"nickname": "万万用户"}, separators=(",", ":")).encode()
        updated = browser.post(
            path, headers=sign(key, path, body, sid=session_id), content=body
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["account"]["nickname"] == "万万用户"

        unchanged_body = json.dumps(
            {"nickname": "旧设备", "initializeOnly": True}, separators=(",", ":")
        ).encode()
        unchanged = browser.post(
            path,
            headers=sign(key, path, unchanged_body, sid=session_id),
            content=unchanged_body,
        )
        assert unchanged.json()["account"]["nickname"] == "万万用户"

        reserved_body = json.dumps({"nickname": "AI"}, separators=(",", ":")).encode()
        reserved = browser.post(
            path,
            headers=sign(key, path, reserved_body, sid=session_id),
            content=reserved_body,
        )
        assert reserved.status_code == 400
        assert reserved.json()["code"] == "INVALID_NICKNAME"
        assert registered["account"]["id"] == updated.json()["account"]["id"]
