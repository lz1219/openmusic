import base64
import hashlib
import hmac
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from ipaddress import ip_address
from secrets import token_urlsafe
from time import time_ns
from typing import Literal, Protocol
from urllib.parse import urlencode, urljoin, urlsplit

import httpx2
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from psycopg import Error as PostgresError
from psycopg.errors import UniqueViolation
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests
from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.accounts.device_proof import (
    DeviceProofError,
    DevicePublicKey,
    VerifiedDeviceProof,
    verify_device_proof,
)
from wanwan.modules.accounts.email_auth import EmailAuthError, SessionAccountProfile
from wanwan.modules.accounts.email_code_api import AuthRequestError, read_auth_request
from wanwan.modules.accounts.email_repository import PostgresEmailAccounts
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.session_api import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    account_profile_payload,
)
from wanwan.modules.accounts.sessions import (
    AccountSessionError,
    RedisAccountSessions,
    SessionCredentials,
)

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
PROFILE_URL = "https://api.github.com/user"
STATE_COOKIE = "wanwan_account_oauth_github"
_STATE_SECONDS = 600
_NO_CACHE = {"Cache-Control": "no-store, private", "Vary": "Cookie"}
_CALLBACK_ERRORS = {
    "ACCOUNT_NOT_FOUND": "github_expired",
    "ACCOUNT_SESSION_INVALID": "github_expired",
    "IDENTITY_ALREADY_BOUND": "github_conflict",
    "PROVIDER_ALREADY_BOUND": "github_conflict",
}
_ERROR_MESSAGES = {
    "ACCOUNT_AUTH_REQUIRED": "请先登录账户",
    "ACCOUNT_SESSION_INVALID": "账户会话已变化，请重新登录",
    "ACCOUNT_RATE_LIMITED": "操作过于频繁，请稍后重试",
    "IDENTITY_NOT_BOUND": "该 GitHub 身份尚未绑定",
    "LAST_LOGIN_METHOD": "请至少保留一种可用的登录方式",
    "AUTH_REQUEST_ORIGIN_DENIED": "请求来源无效",
}

router = APIRouter(prefix="/api/auth")


class GitHubOAuthError(RuntimeError):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class GitHubOAuthSettings:
    origin: str
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    redirect_uri: str
    scope: str = "read:user"

    def __post_init__(self) -> None:
        client = urlsplit(self.client_id)
        callback = urlsplit(self.redirect_uri)
        origin = urlsplit(self.origin)
        if (
            len(self.client_id) > 256
            or not self.client_id
            or len(self.client_secret) > 512
            or not self.client_secret
            or client.scheme
            or client.netloc
            or callback.scheme != origin.scheme
            or callback.netloc != origin.netloc
            or callback.path != "/api/auth/github/callback"
            or callback.query
            or callback.fragment
            or not self.scope
            or len(self.scope) > 128
        ):
            raise ValueError("Invalid GitHub OAuth configuration")


@dataclass(frozen=True)
class GitHubIdentity:
    subject: str
    username: str
    avatar_url: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9]{1,32}", self.subject):
            raise ValueError("Invalid GitHub identity")
        if len(self.username) > 128 or len(self.avatar_url) > 2048:
            raise ValueError("Invalid GitHub profile")


class GitHubAccountStore(Protocol):
    def find_profile(self, account_id: str) -> SessionAccountProfile | None: ...
    def find_by_identity(self, provider: str, subject: str) -> str | None: ...
    def create_external(
        self, provider: str, identity: GitHubIdentity
    ) -> SessionAccountProfile: ...
    def bind_external(
        self,
        account_id: str,
        provider: str,
        identity: GitHubIdentity,
        expected_generation: int,
    ) -> SessionAccountProfile: ...
    def unbind_external(
        self,
        account_id: str,
        provider: str,
        expected_generation: int,
    ) -> SessionAccountProfile: ...


class PostgresGitHubAccounts:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool
        self._profiles = PostgresEmailAccounts(pool)

    def find_profile(self, account_id: str) -> SessionAccountProfile | None:
        return self._profiles.find_profile(account_id)

    def find_by_identity(self, provider: str, subject: str) -> str | None:
        try:
            with self._pool.connection() as connection:
                row = connection.execute(
                    """
                    SELECT i.account_id
                    FROM wanwan.account_identity i
                    JOIN wanwan.account a ON a.id = i.account_id
                    WHERE i.provider = %s AND i.subject = %s
                      AND a.deleted_at_ms IS NULL
                    """,
                    (provider, subject),
                ).fetchone()
            return row[0] if row else None
        except (PostgresError, PoolTimeout, TooManyRequests):
            raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None

    def create_external(
        self, provider: str, identity: GitHubIdentity
    ) -> SessionAccountProfile:
        existing = self.find_by_identity(provider, identity.subject)
        if existing is not None:
            profile = self.find_profile(existing)
            if profile is None:
                raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503)
            return profile

        account_id = f"acct_{token_urlsafe(24)}"
        now = time_ns() // 1_000_000
        try:
            with self._pool.connection() as connection, connection.transaction():
                connection.execute(
                    """
                    INSERT INTO wanwan.account (
                        id, email, email_verified_at_ms, nickname, room_user_id,
                        password_salt, password_hash, created_at_ms, updated_at_ms
                    ) VALUES (%s, NULL, NULL, %s, %s, NULL, NULL, %s, %s)
                    """,
                    (account_id, identity.username, token_urlsafe(18), now, now),
                )
                connection.execute(
                    """
                    INSERT INTO wanwan.account_identity (
                        account_id, provider, subject, username, avatar_url, linked_at_ms
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        account_id,
                        provider,
                        identity.subject,
                        identity.username,
                        identity.avatar_url,
                        now,
                    ),
                )
        except UniqueViolation:
            existing = self.find_by_identity(provider, identity.subject)
            if existing is None:
                raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None
            account_id = existing
        except (PostgresError, PoolTimeout, TooManyRequests):
            raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None

        profile = self.find_profile(account_id)
        if profile is None:
            raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503)
        return profile

    def bind_external(
        self,
        account_id: str,
        provider: str,
        identity: GitHubIdentity,
        expected_generation: int,
    ) -> SessionAccountProfile:
        try:
            with self._pool.connection() as connection, connection.transaction():
                account = connection.execute(
                    "SELECT session_generation FROM wanwan.account WHERE id = %s AND deleted_at_ms IS NULL FOR UPDATE",
                    (account_id,),
                ).fetchone()
                if account is None:
                    raise GitHubOAuthError("ACCOUNT_NOT_FOUND", 404)
                if account[0] != expected_generation:
                    raise GitHubOAuthError("ACCOUNT_SESSION_INVALID", 401)
                current = connection.execute(
                    "SELECT subject FROM wanwan.account_identity WHERE account_id = %s AND provider = %s",
                    (account_id, provider),
                ).fetchone()
                if current is not None and current[0] != identity.subject:
                    raise GitHubOAuthError("PROVIDER_ALREADY_BOUND", 409)
                owner = connection.execute(
                    "SELECT account_id FROM wanwan.account_identity WHERE provider = %s AND subject = %s",
                    (provider, identity.subject),
                ).fetchone()
                if owner is not None and owner[0] != account_id:
                    raise GitHubOAuthError("IDENTITY_ALREADY_BOUND", 409)
                if current is None:
                    connection.execute(
                        """
                        INSERT INTO wanwan.account_identity (
                            account_id, provider, subject, username, avatar_url, linked_at_ms
                        ) VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            account_id,
                            provider,
                            identity.subject,
                            identity.username,
                            identity.avatar_url,
                            time_ns() // 1_000_000,
                        ),
                    )
        except GitHubOAuthError:
            raise
        except UniqueViolation:
            raise GitHubOAuthError("IDENTITY_ALREADY_BOUND", 409) from None
        except (PostgresError, PoolTimeout, TooManyRequests):
            raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None

        profile = self.find_profile(account_id)
        if profile is None:
            raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503)
        return profile

    def unbind_external(
        self,
        account_id: str,
        provider: str,
        expected_generation: int,
    ) -> SessionAccountProfile:
        try:
            with self._pool.connection() as connection, connection.transaction():
                account = connection.execute(
                    """
                    SELECT session_generation, password_hash IS NOT NULL
                    FROM wanwan.account
                    WHERE id = %s AND deleted_at_ms IS NULL
                    FOR UPDATE
                    """,
                    (account_id,),
                ).fetchone()
                if account is None:
                    raise GitHubOAuthError("ACCOUNT_NOT_FOUND", 404)
                if account[0] != expected_generation:
                    raise GitHubOAuthError("ACCOUNT_SESSION_INVALID", 401)
                identity = connection.execute(
                    """
                    SELECT subject FROM wanwan.account_identity
                    WHERE account_id = %s AND provider = %s
                    """,
                    (account_id, provider),
                ).fetchone()
                if identity is None:
                    raise GitHubOAuthError("IDENTITY_NOT_BOUND", 404)
                external_count = connection.execute(
                    "SELECT count(*) FROM wanwan.account_identity WHERE account_id = %s",
                    (account_id,),
                ).fetchone()[0]
                if not account[1] and external_count <= 1:
                    raise GitHubOAuthError("LAST_LOGIN_METHOD", 409)
                connection.execute(
                    "DELETE FROM wanwan.account_identity WHERE account_id = %s AND provider = %s",
                    (account_id, provider),
                )
                connection.execute(
                    """
                    UPDATE wanwan.account
                    SET updated_at_ms = greatest(
                        updated_at_ms,
                        (extract(epoch FROM clock_timestamp()) * 1000)::bigint
                    )
                    WHERE id = %s
                    """,
                    (account_id,),
                )
        except GitHubOAuthError:
            raise
        except (PostgresError, PoolTimeout, TooManyRequests):
            raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None

        profile = self.find_profile(account_id)
        if profile is None:
            raise GitHubOAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503)
        return profile


@dataclass(frozen=True)
class OAuthState:
    purpose: Literal["account-login", "account-bind"]
    return_path: str
    account_id: str
    session_id: str
    generation: int
    device: DevicePublicKey
    expires_at_ms: int


@dataclass
class GitHubOAuthEndpoint:
    settings: GitHubOAuthSettings
    state_secret: bytes = field(repr=False)
    accounts: GitHubAccountStore
    sessions: RedisAccountSessions
    redis: Redis
    client: httpx2.Client
    limit: Callable[[str, str], int]

    def __post_init__(self) -> None:
        if len(self.state_secret) < 32:
            raise ValueError("GitHub OAuth state secret requires at least 32 bytes")

    def start(self, request: Request, source: str) -> JSONResponse:
        retry = self.limit("oauth-start", source)
        if retry:
            return _error("ACCOUNT_RATE_LIMITED", 429, retry)
        purpose_value = request.query_params.get("purpose", "")
        if purpose_value not in {"account-login", "account-bind"}:
            return _error("INVALID_REQUEST", 400)
        purpose: Literal["account-login", "account-bind"] = purpose_value
        return_path = sanitize_return_path(request.query_params.get("returnPath"))
        session_id = ""
        generation = 0

        if purpose == "account-bind":
            token = request.cookies.get(ACCESS_COOKIE, "")
            session = self.sessions.inspect(token)
            if session is None:
                return _error("ACCOUNT_AUTH_REQUIRED", 401)
            profile = self.accounts.find_profile(session.account_id)
            if (
                profile is None
                or profile.account.session_generation != session.generation
            ):
                return _error("ACCOUNT_SESSION_INVALID", 401)
            proof = self._proof(request, b"", session.id, session.key)
            self.sessions.authorize(session, token, proof)
            account_id = session.account_id
            session_id = session.id
            generation = session.generation
        else:
            proof = self._proof(request, b"", "login", None)
            self.sessions.reserve_login(proof)
            account_id = ""

        cookie_token = token_urlsafe(18)
        verifier = token_urlsafe(48)
        state = self._sign_state(
            OAuthState(
                purpose,
                return_path,
                account_id,
                session_id,
                generation,
                proof.key,
                self.sessions.now() + _STATE_SECONDS * 1000,
            )
        )
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .decode("ascii")
            .rstrip("=")
        )
        try:
            stored = self.redis.set(
                self._state_key(cookie_token),
                json.dumps(
                    {"state": _digest(state), "verifier": verifier},
                    separators=(",", ":"),
                ),
                nx=True,
                ex=_STATE_SECONDS,
            )
            if not stored:
                raise GitHubOAuthError("ACCOUNT_SESSION_UNAVAILABLE", 503)
        except RedisError:
            return _error("ACCOUNT_SESSION_UNAVAILABLE", 503)

        query = urlencode(
            {
                "client_id": self.settings.client_id,
                "redirect_uri": self.settings.redirect_uri,
                "scope": self.settings.scope,
                "state": state,
                "allow_signup": "false",
                "prompt": "select_account",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        response = JSONResponse({"url": f"{AUTHORIZE_URL}?{query}"}, headers=_NO_CACHE)
        response.set_cookie(
            STATE_COOKIE,
            cookie_token,
            max_age=_STATE_SECONDS,
            secure=self.settings.origin.startswith("https://"),
            httponly=True,
            samesite="lax",
            path="/api/auth/github",
        )
        return response

    def unbind(self, request: Request, body: bytes) -> SessionAccountProfile:
        token = request.cookies.get(ACCESS_COOKIE, "")
        session = self.sessions.inspect(token)
        if session is None:
            raise AccountSessionError("ACCOUNT_AUTH_REQUIRED")
        profile = self.accounts.find_profile(session.account_id)
        if profile is None or profile.account.session_generation != session.generation:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        proof = self._proof(request, body, session.id, session.key)
        self.sessions.authorize(session, token, proof)
        return self.accounts.unbind_external(
            session.account_id, "github", session.generation
        )

    async def callback(self, request: Request, source: str) -> RedirectResponse:
        raw_state = request.query_params.get("state", "")
        state = self._verify_state(raw_state, self.sessions.now())
        return_path = sanitize_return_path(state.return_path)
        try:
            retry = await run_in_threadpool(self.limit, "oauth-callback", source)
            if retry:
                return self._redirect(return_path, "github_error")
            cookie_token = request.cookies.get(STATE_COOKIE, "")
            verifier = await run_in_threadpool(
                self._consume_state, cookie_token, raw_state
            )
            if verifier is None:
                return self._redirect(return_path, "github_expired")

            current_token = request.cookies.get(ACCESS_COOKIE, "")
            current = await run_in_threadpool(self.sessions.inspect, current_token)
            if state.purpose == "account-bind" and (
                current is None
                or current.id != state.session_id
                or current.account_id != state.account_id
                or current.generation != state.generation
                or current.key != state.device
            ):
                return self._redirect(return_path, "github_expired")

            code = request.query_params.get("code", "")
            if not code or len(code) > 4096:
                return self._redirect(return_path, "github_error")
            access_token = await run_in_threadpool(self._exchange_code, code, verifier)
            identity = await run_in_threadpool(self._fetch_identity, access_token)
            if state.purpose == "account-bind":
                profile = await run_in_threadpool(
                    self.accounts.bind_external,
                    state.account_id,
                    "github",
                    identity,
                    state.generation,
                )
                result = "github_bound"
                session_generation = state.generation
            else:
                profile = await run_in_threadpool(
                    self.accounts.create_external, "github", identity
                )
                result = "github_logged_in"
                session_generation = profile.account.session_generation
            pair = await run_in_threadpool(
                self.sessions.issue,
                profile.account.id,
                state.device,
                session_generation,
            )
        except (
            GitHubOAuthError,
            AccountSessionError,
            EmailAuthError,
            VerificationUnavailable,
        ) as error:
            code_value = getattr(error, "code", "github_error")
            return self._redirect(
                return_path, _CALLBACK_ERRORS.get(code_value, "github_error")
            )

        for token, refresh in (
            (current_token, False),
            (request.cookies.get(REFRESH_COOKIE, ""), True),
        ):
            if token:
                await run_in_threadpool(self.sessions.revoke, token, refresh=refresh)
        response = self._redirect(return_path, result)
        self._set_session_cookies(response, pair)
        return response

    def _proof(
        self,
        request: Request,
        body: bytes,
        session_id: str,
        key: DevicePublicKey | None,
    ) -> VerifiedDeviceProof:
        try:
            raw_path = request.scope.get("raw_path")
            target = (
                raw_path.decode("ascii") if raw_path is not None else request.url.path
            )
            query = request.scope["query_string"]
            if query:
                target += "?" + query.decode("ascii")
        except UnicodeError:
            raise DeviceProofError() from None
        return verify_device_proof(
            request.headers.get("x-openmusic-device", ""),
            method=request.method,
            request_target=target,
            body=body,
            session_id=session_id,
            now_ms=self.sessions.now(),
            expected_key=key,
        )

    def _sign_state(self, state: OAuthState) -> str:
        payload = json.dumps(
            {
                "v": 1,
                "purpose": state.purpose,
                "returnPath": state.return_path,
                "accountId": state.account_id,
                "sessionId": state.session_id,
                "generation": state.generation,
                "device": {"x": state.device.x, "y": state.device.y},
                "expiresAt": state.expires_at_ms,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        signature = hmac.new(
            self.state_secret, encoded.encode("ascii"), hashlib.sha256
        ).digest()
        return (
            encoded
            + "."
            + base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        )

    def _verify_state(self, value: str, now: int) -> OAuthState:
        if len(value) > 8192:
            raise GitHubOAuthError("ACCOUNT_SESSION_INVALID", 401)
        try:
            encoded, signature = value.split(".", 1)
            expected = hmac.new(
                self.state_secret, encoded.encode("ascii"), hashlib.sha256
            ).digest()
            actual = _decode(signature)
            if not hmac.compare_digest(expected, actual):
                raise ValueError
            payload = json.loads(_decode(encoded))
            if (
                payload.get("v") != 1
                or payload.get("purpose") not in {"account-login", "account-bind"}
                or not isinstance(payload.get("expiresAt"), int)
                or payload["expiresAt"] <= now
                or not isinstance(payload.get("accountId"), str)
                or not isinstance(payload.get("sessionId"), str)
                or not isinstance(payload.get("generation"), int)
                or not isinstance(payload.get("returnPath"), str)
                or not isinstance(payload.get("device"), dict)
            ):
                raise ValueError
            return OAuthState(
                payload["purpose"],
                sanitize_return_path(payload["returnPath"]),
                payload["accountId"],
                payload["sessionId"],
                payload["generation"],
                DevicePublicKey.from_jwk(
                    {
                        "kty": "EC",
                        "crv": "P-256",
                        **payload["device"],
                    }
                ),
                payload["expiresAt"],
            )
        except (ValueError, TypeError, DeviceProofError):
            raise GitHubOAuthError("ACCOUNT_SESSION_INVALID", 401) from None

    def _consume_state(self, cookie_token: str, state: str) -> str | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{24}", cookie_token):
            return None
        try:
            value = self.redis.eval(
                """
                local raw = redis.call('GET', KEYS[1])
                if not raw then return nil end
                local data = cjson.decode(raw)
                if data.state ~= ARGV[1] then return nil end
                redis.call('DEL', KEYS[1])
                return data.verifier
                """,
                1,
                self._state_key(cookie_token),
                _digest(state),
            )
        except RedisError:
            raise GitHubOAuthError("ACCOUNT_SESSION_UNAVAILABLE", 503) from None
        return value.decode() if isinstance(value, bytes) else value

    def _exchange_code(self, code: str, verifier: str) -> str:
        try:
            response = self.client.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.settings.redirect_uri,
                    "client_id": self.settings.client_id,
                    "client_secret": self.settings.client_secret,
                    "code_verifier": verifier,
                },
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Wanwan/1",
                },
                follow_redirects=False,
            )
            response.raise_for_status()
            if len(response.content) > 16384:
                raise ValueError
            data = response.json()
            access_token = data.get("access_token") if isinstance(data, dict) else None
            if (
                not isinstance(access_token, str)
                or not access_token
                or len(access_token) > 2048
            ):
                raise ValueError
            return access_token
        except (httpx2.HTTPError, ValueError, TypeError):
            raise GitHubOAuthError("GITHUB_OAUTH_UNAVAILABLE", 502) from None

    def _fetch_identity(self, access_token: str) -> GitHubIdentity:
        try:
            response = self.client.get(
                PROFILE_URL,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "Wanwan/1",
                },
                follow_redirects=False,
            )
            response.raise_for_status()
            if len(response.content) > 32768:
                raise ValueError
            data = response.json()
            if not isinstance(data, dict):
                raise TypeError
            return GitHubIdentity(
                str(data.get("id", "")),
                str(data.get("login", "")),
                str(data.get("avatar_url", "")),
            )
        except (httpx2.HTTPError, ValueError, TypeError):
            raise GitHubOAuthError("GITHUB_PROFILE_UNAVAILABLE", 502) from None

    @staticmethod
    def _state_key(token: str) -> str:
        return f"wanwan:auth:oauth:github:{token}"

    def _redirect(self, return_path: str, result: str) -> RedirectResponse:
        separator = "&" if "?" in return_path else "?"
        response = RedirectResponse(
            f"{return_path}{separator}account_auth={result}",
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )
        response.delete_cookie(
            STATE_COOKIE,
            path="/api/auth/github",
            secure=self.settings.origin.startswith("https://"),
            httponly=True,
            samesite="lax",
        )
        return response

    def _set_session_cookies(
        self, response: RedirectResponse, pair: SessionCredentials
    ) -> None:
        now = self.sessions.now()
        secure = self.settings.origin.startswith("https://")
        response.set_cookie(
            ACCESS_COOKIE,
            pair.access,
            max_age=max(0, (pair.session.access_until_ms - now + 999) // 1000),
            secure=secure,
            httponly=True,
            samesite="lax",
        )
        response.set_cookie(
            REFRESH_COOKIE,
            pair.refresh,
            max_age=max(0, (pair.session.refresh_until_ms - now + 999) // 1000),
            secure=secure,
            httponly=True,
            samesite="lax",
        )


def sanitize_return_path(value: object) -> str:
    if not isinstance(value, str) or not value:
        return "/"
    if (
        len(value) > 512
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(character) < 32 for character in value)
    ):
        return "/"
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return "/"
    return value


@router.get("/github/start")
async def github_start(request: Request) -> JSONResponse:
    try:
        endpoint = _endpoint(request)
        origin = request.headers.get("origin")
        if origin is not None and origin != endpoint.settings.origin:
            return _error("AUTH_REQUEST_ORIGIN_DENIED", 403)
        source = _request_source(request)
        return await run_in_threadpool(endpoint.start, request, source)
    except (GitHubOAuthError, DeviceProofError, AccountSessionError) as error:
        return _error(error.code, getattr(error, "status", 400))
    except EmailAuthError as error:
        return _error(error.code, error.status)
    except VerificationUnavailable:
        return _error("ACCOUNT_SESSION_UNAVAILABLE", 503)


@router.post("/identities/github/unbind")
async def github_unbind(request: Request) -> JSONResponse:
    try:
        endpoint = _endpoint(request)
        body, _source = await read_auth_request(
            request, endpoint.settings.origin, json_required=False
        )
        profile = await run_in_threadpool(endpoint.unbind, request, body)
        return JSONResponse(
            {"ok": True, "account": account_profile_payload(profile)},
            headers=_NO_CACHE,
        )
    except AuthRequestError as error:
        return error.response()
    except (GitHubOAuthError, DeviceProofError, AccountSessionError) as error:
        return _error(error.code, getattr(error, "status", 400))
    except EmailAuthError as error:
        return _error(error.code, error.status)
    except VerificationUnavailable:
        return _error("ACCOUNT_SESSION_UNAVAILABLE", 503)


@router.get("/github/callback")
async def github_callback(request: Request) -> RedirectResponse:
    try:
        endpoint = _endpoint(request)
        source = _request_source(request)
        return await endpoint.callback(request, source)
    except (GitHubOAuthError, DeviceProofError, AccountSessionError) as error:
        if "endpoint" in locals():
            return endpoint._redirect(
                "/", _CALLBACK_ERRORS.get(error.code, "github_error")
            )
        return RedirectResponse("/?account_auth=github_error", status_code=302)
    except VerificationUnavailable:
        if "endpoint" in locals():
            return endpoint._redirect("/", "github_error")
        return RedirectResponse("/?account_auth=github_error", status_code=302)


def _endpoint(request: Request) -> GitHubOAuthEndpoint:
    endpoint = getattr(request.app.state, "github_oauth_endpoint", None)
    if endpoint is None:
        raise GitHubOAuthError("GITHUB_OAUTH_NOT_CONFIGURED", 404)
    return endpoint


def _error(code: str, status: int, retry_after: int = 0) -> JSONResponse:
    response = JSONResponse(
        {
            "code": code,
            "error": _ERROR_MESSAGES.get(
                code, "GitHub 登录暂不可用" if status >= 500 else "GitHub 登录请求无效"
            ),
        },
        status_code=status,
        headers=_NO_CACHE,
    )
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _callback_url(origin: str) -> str:
    return urljoin(origin.rstrip("/") + "/", "api/auth/github/callback")


def _request_source(request: Request) -> str:
    try:
        address = ip_address(request.client.host if request.client else "")
    except ValueError:
        raise GitHubOAuthError("AUTH_REQUEST_ORIGIN_DENIED", 403) from None
    return str(getattr(address, "ipv4_mapped", None) or address)
