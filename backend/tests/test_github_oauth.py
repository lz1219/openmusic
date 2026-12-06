from dataclasses import replace

import fakeredis
import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient
from test_account_session_http import HEADERS, ORIGIN, encode, sign

from wanwan.modules.accounts.device_proof import DevicePublicKey
from wanwan.modules.accounts.email_auth import EmailAccount, SessionAccountProfile
from wanwan.modules.accounts.email_code_setup import EmailCodeSettings
from wanwan.modules.accounts.github_oauth import (
    GitHubIdentity,
    GitHubOAuthEndpoint,
    GitHubOAuthError,
    GitHubOAuthSettings,
)
from wanwan.modules.accounts.github_oauth import (
    router as github_oauth_router,
)
from wanwan.modules.accounts.sessions import RedisAccountSessions

ACCESS_COOKIE = "wanwan_account_access"
BASE_ENV = {
    "WANWAN_EMAIL_CODE_ENABLED": "1",
    "WANWAN_AUTH_ORIGIN": ORIGIN,
    "WANWAN_AUTH_REDIS_URL": "redis://127.0.0.1:6379/15",
    "WANWAN_EMAIL_VERIFICATION_SECRET": "x" * 32,
    "WANWAN_TURNSTILE_SECRET": "turnstile-fixture",
    "WANWAN_TURNSTILE_SITE_KEY": "site-fixture",
    "WANWAN_DEVICE_SESSIONS_ENABLED": "1",
    "WANWAN_SMTP_HOST": "smtp.example",
    "WANWAN_SMTP_SENDER": "fixture@example.test",
}


class FakeAccounts:
    def __init__(self) -> None:
        self.profiles: dict[str, SessionAccountProfile] = {}
        self.owners: dict[tuple[str, str], str] = {}
        self.created = 0
        self.bound = 0

    def find_profile(self, account_id: str) -> SessionAccountProfile | None:
        return self.profiles.get(account_id)

    def find_by_identity(self, provider: str, subject: str) -> str | None:
        return self.owners.get((provider, subject))

    def create_external(
        self, provider: str, identity: GitHubIdentity
    ) -> SessionAccountProfile:
        existing = self.find_by_identity(provider, identity.subject)
        if existing:
            return self.profiles[existing]
        account = EmailAccount(
            f"acct_oauth_{self.created:016d}",
            None,
            None,
            identity.username,
            f"room{self.created:08d}",
            1,
        )
        profile = SessionAccountProfile(
            account,
            False,
            (
                {
                    "provider": provider,
                    "username": identity.username,
                    "avatarUrl": identity.avatar_url,
                    "linkedAt": 1,
                },
            ),
        )
        self.profiles[account.id] = profile
        self.owners[(provider, identity.subject)] = account.id
        self.created += 1
        return profile

    def unbind_external(
        self,
        account_id: str,
        provider: str,
        expected_generation: int,
    ) -> SessionAccountProfile:
        profile = self.profiles[account_id]
        if profile.account.session_generation != expected_generation:
            raise GitHubOAuthError("ACCOUNT_SESSION_INVALID", 401)
        matching = [
            item for item in profile.identities if item.get("provider") == provider
        ]
        if not matching:
            raise GitHubOAuthError("IDENTITY_NOT_BOUND", 404)
        external = [
            item for item in profile.identities if item.get("provider") != "email"
        ]
        if not profile.has_password and len(external) <= 1:
            raise GitHubOAuthError("LAST_LOGIN_METHOD", 409)
        self.profiles[account_id] = replace(
            profile,
            identities=tuple(
                item for item in profile.identities if item.get("provider") != provider
            ),
        )
        return self.profiles[account_id]

    def bind_external(
        self,
        account_id: str,
        provider: str,
        identity: GitHubIdentity,
        expected_generation: int,
    ) -> SessionAccountProfile:
        if self.profiles[account_id].account.session_generation != expected_generation:
            raise GitHubOAuthError("ACCOUNT_SESSION_INVALID", 401)
        owner = self.owners.get((provider, identity.subject))
        if owner is not None and owner != account_id:
            raise GitHubOAuthError("IDENTITY_ALREADY_BOUND", 409)
        self.owners[(provider, identity.subject)] = account_id
        profile = self.profiles[account_id]
        profile = replace(
            profile,
            identities=(
                *tuple(
                    item
                    for item in profile.identities
                    if item.get("provider") != provider
                ),
                {
                    "provider": provider,
                    "username": identity.username,
                    "avatarUrl": identity.avatar_url,
                    "linkedAt": 2,
                },
            ),
        )
        self.profiles[account_id] = profile
        self.bound += 1
        return profile


def make_app(
    accounts: FakeAccounts,
    *,
    origin: str = ORIGIN,
    upstream_failure: bool = False,
):
    redis = fakeredis.FakeRedis()
    sessions = RedisAccountSessions(redis)
    calls: list[str] = []

    def upstream(request: httpx2.Request) -> httpx2.Response:
        calls.append(f"{request.method} {request.url.path}")
        if upstream_failure:
            raise httpx2.ConnectError("fixture upstream unavailable", request=request)
        if upstream_failure:
            raise httpx2.ConnectError("fixture upstream unavailable", request=request)
        if request.url.path == "/login/oauth/access_token":
            assert request.content
            return httpx2.Response(200, json={"access_token": "fixture-token"})
        if request.url.path == "/user":
            assert request.headers["authorization"] == "Bearer fixture-token"
            return httpx2.Response(
                200,
                json={
                    "id": "123456789",
                    "login": "fixture-user",
                    "avatar_url": "https://avatars.example/u",
                },
            )
        return httpx2.Response(404)

    endpoint = GitHubOAuthEndpoint(
        GitHubOAuthSettings(
            origin,
            "client-fixture",
            "secret-fixture",
            f"{origin}/api/auth/github/callback",
        ),
        b"x" * 32,
        accounts,
        sessions,
        redis,
        httpx2.Client(transport=httpx2.MockTransport(upstream)),
        lambda _operation, _source: 0,
    )
    app = FastAPI()
    app.state.github_oauth_endpoint = endpoint
    app.include_router(github_oauth_router)
    return app, sessions, calls


def proof(key, target: str, sid: str) -> dict[str, str]:
    headers = sign(key, target, b"", sid=sid, method="GET")
    return {"X-OpenMusic-Device": headers["X-OpenMusic-Device"]}


def public_key(key) -> tuple[str, str]:
    numbers = key.public_key().public_numbers()
    return (
        encode(numbers.x.to_bytes(32, "big")),
        encode(numbers.y.to_bytes(32, "big")),
    )


def test_github_login_creates_account_and_rejects_replay() -> None:
    accounts = FakeAccounts()
    app, sessions, calls = make_app(accounts)
    key = ec.generate_private_key(ec.SECP256R1())
    target = "/api/auth/github/start?purpose=account-login&returnPath=%2Fhome"
    with TestClient(
        app,
        base_url=ORIGIN,
        client=("192.0.2.14", 2040),
        follow_redirects=False,
    ) as browser:
        started = browser.get(
            target, headers={**HEADERS, **proof(key, target, "login")}
        )
        assert started.status_code == 200, started.text
        authorize = started.json()["url"]
        state = httpx2.URL(authorize).params["state"]
        callback = f"/api/auth/github/callback?code=fixture&state={state}"
        completed = browser.get(callback)
        assert completed.status_code == 302
        assert completed.headers["location"] == "/home?account_auth=github_logged_in"
        access = browser.cookies.get(ACCESS_COOKIE)
        assert access and sessions.inspect(access) is not None
        replay = browser.get(callback)
        assert replay.status_code == 302
        assert replay.headers["location"] == "/home?account_auth=github_expired"
        assert calls == ["POST /login/oauth/access_token", "GET /user"]
        assert accounts.created == 1


def test_github_bind_requires_current_session_and_writes_identity() -> None:
    accounts = FakeAccounts()
    profile = SessionAccountProfile(
        EmailAccount(
            "acct_existing12345678",
            None,
            None,
            "existing",
            "roomExisting",
            1,
        ),
        False,
        (),
    )
    accounts.profiles[profile.account.id] = profile
    app, sessions, _calls = make_app(accounts)
    key = ec.generate_private_key(ec.SECP256R1())
    pair = sessions.issue(profile.account.id, DevicePublicKey(*public_key(key)), 0)
    target = "/api/auth/github/start?purpose=account-bind&returnPath=%2Fsettings"
    with TestClient(
        app,
        base_url=ORIGIN,
        client=("192.0.2.14", 2040),
        follow_redirects=False,
    ) as browser:
        browser.cookies.set(ACCESS_COOKIE, pair.access)
        started = browser.get(
            target,
            headers={**HEADERS, **proof(key, target, pair.session.id)},
        )
        assert started.status_code == 200, started.text
        state = httpx2.URL(started.json()["url"]).params["state"]
        callback = browser.get(f"/api/auth/github/callback?code=fixture&state={state}")
        assert callback.status_code == 302
        assert callback.headers["location"] == "/settings?account_auth=github_bound"
        assert accounts.bound == 1
        assert accounts.find_by_identity("github", "123456789") == profile.account.id


def test_github_upstream_failure_returns_to_original_page() -> None:
    accounts = FakeAccounts()
    app, _sessions, _calls = make_app(accounts, upstream_failure=True)
    key = ec.generate_private_key(ec.SECP256R1())
    target = "/api/auth/github/start?purpose=account-login&returnPath=%2Fdiscover"
    with TestClient(
        app,
        base_url=ORIGIN,
        client=("192.0.2.14", 2040),
        follow_redirects=False,
    ) as browser:
        started = browser.get(
            target, headers={**HEADERS, **proof(key, target, "login")}
        )
        assert started.status_code == 200, started.text
        state = httpx2.URL(started.json()["url"]).params["state"]
        failed = browser.get(f"/api/auth/github/callback?code=fixture&state={state}")
        assert failed.status_code == 302
        assert failed.headers["location"] == "/discover?account_auth=github_error"
        assert accounts.created == 0


def test_github_settings_require_pair_and_device_sessions(monkeypatch) -> None:
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("WANWAN_GITHUB_CLIENT_ID", "client-fixture")
    monkeypatch.delenv("WANWAN_GITHUB_CLIENT_SECRET", raising=False)
    with pytest.raises(ValueError, match="both client ID and client secret"):
        EmailCodeSettings.from_environment()

    monkeypatch.setenv("WANWAN_GITHUB_CLIENT_SECRET", "secret-fixture")
    monkeypatch.setenv("WANWAN_DEVICE_SESSIONS_ENABLED", "0")
    with pytest.raises(ValueError, match="requires device sessions"):
        EmailCodeSettings.from_environment()

    monkeypatch.setenv("WANWAN_DEVICE_SESSIONS_ENABLED", "1")
    settings = EmailCodeSettings.from_environment()
    assert settings is not None
    assert settings.github is not None
    assert settings.github.redirect_uri == f"{ORIGIN}/api/auth/github/callback"


def test_github_bind_rejects_session_generation_changed_during_oauth() -> None:
    accounts = FakeAccounts()
    old_profile = SessionAccountProfile(
        EmailAccount(
            "acct_generation123456",
            None,
            None,
            "existing",
            "roomExisting",
            1,
            0,
        ),
        False,
        (),
    )
    accounts.profiles[old_profile.account.id] = old_profile
    app, sessions, _calls = make_app(accounts)
    key = ec.generate_private_key(ec.SECP256R1())
    pair = sessions.issue(old_profile.account.id, DevicePublicKey(*public_key(key)), 0)
    target = "/api/auth/github/start?purpose=account-bind&returnPath=%2Fsettings"
    with TestClient(
        app,
        base_url=ORIGIN,
        client=("192.0.2.14", 2040),
        follow_redirects=False,
    ) as browser:
        browser.cookies.set(ACCESS_COOKIE, pair.access)
        started = browser.get(
            target,
            headers=proof(key, target, pair.session.id),
        )
        assert started.status_code == 200, started.text
        state = httpx2.URL(started.json()["url"]).params["state"]
        accounts.profiles[old_profile.account.id] = replace(
            old_profile, account=replace(old_profile.account, session_generation=1)
        )
        callback = browser.get(f"/api/auth/github/callback?code=fixture&state={state}")
        assert callback.status_code == 302
        assert callback.headers["location"] == "/settings?account_auth=github_expired"
        assert accounts.bound == 0


def test_github_loopback_http_session_cookies_are_not_secure() -> None:
    origin = "http://localhost:3000"
    accounts = FakeAccounts()
    app, sessions, _calls = make_app(accounts, origin=origin)
    endpoint = app.state.github_oauth_endpoint
    key = ec.generate_private_key(ec.SECP256R1())
    profile = accounts.create_external(
        "github", GitHubIdentity("123456789", "fixture-user", "")
    )
    pair = sessions.issue(profile.account.id, DevicePublicKey(*public_key(key)), 0)
    redirect = RedirectResponse("/")
    endpoint._set_session_cookies(redirect, pair)
    cookies = redirect.headers.getlist("set-cookie")
    assert len(cookies) == 2
    assert all("Secure" not in cookie for cookie in cookies)


def test_github_unbind_requires_signature_and_preserves_last_method() -> None:
    accounts = FakeAccounts()
    linked_profile = SessionAccountProfile(
        EmailAccount(
            "acct_linked123456789",
            "fixture@example.test",
            1,
            "linked",
            "roomLinked",
            1,
        ),
        True,
        (
            {"provider": "email", "username": "", "avatarUrl": "", "linkedAt": 1},
            {
                "provider": "github",
                "username": "fixture",
                "avatarUrl": "",
                "linkedAt": 2,
            },
        ),
    )
    accounts.profiles[linked_profile.account.id] = linked_profile
    app, sessions, _calls = make_app(accounts)
    key = ec.generate_private_key(ec.SECP256R1())
    pair = sessions.issue(
        linked_profile.account.id, DevicePublicKey(*public_key(key)), 0
    )
    path = "/api/auth/identities/github/unbind"
    with TestClient(
        app,
        base_url=ORIGIN,
        client=("192.0.2.14", 2040),
        follow_redirects=False,
    ) as browser:
        browser.cookies.set(ACCESS_COOKIE, pair.access)
        unsigned = browser.post(path)
        assert unsigned.status_code == 403
        signed = browser.post(
            path,
            headers=sign(key, path, b"", sid=pair.session.id, method="POST"),
        )
        assert signed.status_code == 200, signed.text
        assert [
            item["provider"] for item in signed.json()["account"]["identities"]
        ] == ["email"]

    oauth_only = SessionAccountProfile(
        EmailAccount(
            "acct_oauthonly1234567",
            None,
            None,
            "oauth",
            "roomOauth",
            1,
        ),
        False,
        ({"provider": "github", "username": "oauth", "avatarUrl": "", "linkedAt": 2},),
    )
    accounts.profiles[oauth_only.account.id] = oauth_only
    pair = sessions.issue(oauth_only.account.id, DevicePublicKey(*public_key(key)), 0)
    with TestClient(
        app,
        base_url=ORIGIN,
        client=("192.0.2.14", 2040),
        follow_redirects=False,
    ) as browser:
        browser.cookies.set(ACCESS_COOKIE, pair.access)
        refused = browser.post(
            path,
            headers=sign(key, path, b"", sid=pair.session.id, method="POST"),
        )
        assert refused.status_code == 409
        assert refused.json()["code"] == "LAST_LOGIN_METHOD"
        assert (
            accounts.profiles[oauth_only.account.id].identities == oauth_only.identities
        )
