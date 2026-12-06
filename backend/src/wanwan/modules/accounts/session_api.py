import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from unicodedata import category, combining

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from wanwan.infrastructure.providers.turnstile import HumanCheckError
from wanwan.modules.accounts.device_proof import (
    DeviceProofError,
    DevicePublicKey,
    VerifiedDeviceProof,
    verify_device_proof,
)
from wanwan.modules.accounts.email_auth import (
    EmailAuthError,
    EmailAuthService,
    SessionAccountProfile,
)
from wanwan.modules.accounts.email_code_api import (
    AuthRequestError,
    EmailCodeInput,
    read_auth_request,
)
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.passwords import PasswordVerificationBusy
from wanwan.modules.accounts.sessions import (
    AccountSession,
    AccountSessionError,
    RedisAccountSessions,
    SessionCredentials,
)

router = APIRouter(prefix="/api/auth")
bootstrap_router = APIRouter(prefix="/api/session")
ACCESS_COOKIE = "wanwan_account_access"
REFRESH_COOKIE = "wanwan_account_refresh"
_NO_CACHE = {"Cache-Control": "no-store, private", "Vary": "Cookie"}
_MESSAGES = {
    "AUTH_INVALID": "邮箱或密码错误",
    "INVALID_EMAIL": "请输入有效的邮箱地址",
    "EMAIL_DOMAIN_NOT_ALLOWED": "该邮箱域名暂不支持注册",
    "INVALID_EMAIL_CODE": "验证码无效或已过期",
    "INVALID_PASSWORD": "密码长度需为 8–128 位",
    "EMAIL_ALREADY_REGISTERED": "该邮箱已注册，请直接登录",
    "ACCOUNT_DEVICE_PROOF_REQUIRED": "设备验证失败，请在当前设备重新登录",
    "ACCOUNT_DEVICE_CLOCK_SKEW": "设备时间与站点时间相差过大，请同步系统时间",
    "ACCOUNT_DEVICE_PROOF_REPLAY": "设备证明已使用，请重试",
    "ACCOUNT_REFRESH_INVALID": "登录已过期，请重新登录",
    "ACCOUNT_SESSION_INVALID": "登录已过期，请重新登录",
    "ACCOUNT_STORAGE_UNAVAILABLE": "账户服务暂不可用，请稍后重试",
    "ACCOUNT_RATE_LIMITED": "账户操作过于频繁，请稍后重试",
    "HUMAN_CHECK_REQUIRED": "请先完成人机校验",
    "HUMAN_CHECK_FAILED": "人机校验未通过或已过期，请重新验证",
    "INVALID_NICKNAME": "请输入有效的昵称",
}


class LoginBody(EmailCodeInput):
    password: str = Field(min_length=1, max_length=128, repr=False)


class RegisterBody(LoginBody):
    code: str = Field(pattern=r"^[0-9]{6}$", repr=False)


class NicknameBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    nickname: str = Field(max_length=200)
    initialize_only: bool = Field(default=False, alias="initializeOnly")


@dataclass(frozen=True)
class AccountSessionEndpoint:
    origin: str
    turnstile_site_key: str
    auth: EmailAuthService
    sessions: RedisAccountSessions
    find_profile: Callable[[str], SessionAccountProfile | None]
    limit: Callable[[str, str, str], int]
    verify_challenge: Callable[[str, str], None]
    github_enabled: bool = False
    update_nickname: (
        Callable[[str, str, int, bool], SessionAccountProfile | None] | None
    ) = None

    def login_or_register(
        self,
        request: Request,
        source: str,
        body: bytes,
        payload: LoginBody,
    ) -> JSONResponse:
        operation: Literal["login", "register"] = (
            "register" if isinstance(payload, RegisterBody) else "login"
        )
        retry = self.limit(operation, source, payload.email.strip().lower())
        if retry:
            return _error("ACCOUNT_RATE_LIMITED", 429, retry)
        proof = self._proof(request, body, "login")
        self.sessions.reserve_login(proof)
        self.verify_challenge(payload.turnstile_token, source)
        if isinstance(payload, RegisterBody):
            account = self.auth.register(payload.email, payload.password, payload.code)
        else:
            account = self.auth.login(payload.email, payload.password)
        profile = self._require_profile(account.id)
        if account.session_generation != profile.account.session_generation:
            raise AccountSessionError("AUTH_INVALID")
        self._revoke_cookies(request)
        pair = self.sessions.issue(account.id, proof.key, account.session_generation)
        return _signed_in(
            pair,
            profile,
            self.sessions.now(),
            201 if operation == "register" else 200,
            self.origin.startswith("https://"),
        )

    def bootstrap(self, request: Request) -> JSONResponse:
        session = self.sessions.inspect(request.cookies.get(ACCESS_COOKIE, ""))
        profile = self.profile_for_session(session) if session is not None else None
        if profile is None:
            return _response({"authenticated": False, "loginRequired": True})
        client_id = profile.account.room_user_id
        if not client_id:
            raise AccountSessionError("ACCOUNT_IDENTITY_MISMATCH", 409)
        return _response(
            {"authenticated": True, "loginRequired": False, "clientId": client_id}
        )

    def read_session(self, request: Request) -> JSONResponse:
        session = self.sessions.inspect(request.cookies.get(ACCESS_COOKIE, ""))
        if session is not None:
            profile = self.profile_for_session(session)
            if profile is not None:
                return _response(
                    {
                        "authenticated": True,
                        "account": account_profile_payload(profile),
                        "session": _metadata(session, self.sessions.now()),
                    }
                )
        refresh = self.sessions.inspect(
            request.cookies.get(REFRESH_COOKIE, ""), refresh=True
        )
        if refresh is not None and self.profile_for_session(refresh) is None:
            refresh = None
        return _response(
            {
                "authenticated": False,
                "account": None,
                "anonymousAllowed": False,
                "refreshAvailable": refresh is not None,
                "deviceSessionId": refresh.id if refresh else "",
                "serverTime": self.sessions.now(),
            }
        )

    def refresh(self, request: Request, source: str, body: bytes) -> JSONResponse:
        retry = self.limit("refresh", source, "")
        if retry:
            return _error("ACCOUNT_RATE_LIMITED", 429, retry)
        token = request.cookies.get(REFRESH_COOKIE, "")
        session = self.sessions.inspect(token, refresh=True)
        if session is None:
            raise AccountSessionError("ACCOUNT_REFRESH_INVALID")
        proof = self._proof(request, body, session.id, session.key)
        profile = self.profile_for_session(session)
        if profile is None:
            raise AccountSessionError("ACCOUNT_REFRESH_INVALID")
        pair = self.sessions.rotate(session, token, proof)
        return _signed_in(
            pair,
            profile,
            self.sessions.now(),
            secure=self.origin.startswith("https://"),
        )

    def require_signed_account(self, request: Request, body: bytes) -> str:
        return self.require_signed_session(request, body).account_id

    def require_signed_session(self, request: Request, body: bytes) -> AccountSession:
        token = request.cookies.get(ACCESS_COOKIE, "")
        session = self.sessions.inspect(token)
        if session is None:
            raise AccountSessionError("ACCOUNT_AUTH_REQUIRED")
        proof = self._proof(request, body, session.id, session.key)
        self.sessions.authorize(session, token, proof)
        if self.profile_for_session(session) is None:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        return session

    def require_active_cookie_session(self, request: Request) -> AccountSession:
        session = self.sessions.inspect(request.cookies.get(ACCESS_COOKIE, ""))
        if session is None:
            raise AccountSessionError("ACCOUNT_AUTH_REQUIRED")
        if self.profile_for_session(session) is None:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        return session

    def profile_for_session(
        self, session: AccountSession
    ) -> SessionAccountProfile | None:
        profile = self.find_profile(session.account_id)
        if profile is None or profile.account.session_generation != session.generation:
            return None
        return profile

    def set_nickname(self, request: Request, body: bytes) -> JSONResponse:
        session = self.require_signed_session(request, body)
        retry = self.limit("nickname", session.account_id, "")
        if retry:
            raise AccountSessionError("ACCOUNT_RATE_LIMITED", 429)
        payload = NicknameBody.model_validate_json(body)
        profile = self._require_profile(session.account_id)
        if payload.initialize_only and profile.account.nickname:
            return _response({"ok": True, "account": account_profile_payload(profile)})
        nickname = normalize_nickname(payload.nickname)
        if self.update_nickname is None:
            raise AccountSessionError("ACCOUNT_STORAGE_UNAVAILABLE", 503)
        updated = self.update_nickname(
            session.account_id,
            nickname,
            session.generation,
            payload.initialize_only,
        )
        if updated is None:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        return _response({"ok": True, "account": account_profile_payload(updated)})

    def reset_password(
        self, request: Request, source: str, payload: RegisterBody
    ) -> JSONResponse:
        retry = self.limit("password-reset", source, payload.email.strip().lower())
        if retry:
            return _error("ACCOUNT_RATE_LIMITED", 429, retry)
        self.verify_challenge(payload.turnstile_token, source)
        request.state.password_reset = self.auth.reset_password(
            payload.email, payload.password, payload.code
        )
        return _response({"ok": True})

    def logout(self, request: Request) -> JSONResponse:
        self._revoke_cookies(request)
        response = _response({"ok": True})
        for name in (ACCESS_COOKIE, REFRESH_COOKIE):
            response.delete_cookie(
                name,
                secure=self.origin.startswith("https://"),
                httponly=True,
                samesite="lax",
            )
        return response

    def _revoke_cookies(self, request: Request) -> None:
        revoked_session_ids = set()
        for cookie, refresh in ((ACCESS_COOKIE, False), (REFRESH_COOKIE, True)):
            token = request.cookies.get(cookie, "")
            if self.sessions.revoke(token, refresh=refresh):
                revoked_session_ids.add(token.partition(".")[0])
        request.state.revoked_session_ids = revoked_session_ids

    def _require_profile(self, account_id: str) -> SessionAccountProfile:
        profile = self.find_profile(account_id)
        if profile is None:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        return profile

    def _proof(
        self,
        request: Request,
        body: bytes,
        sid: str,
        key: DevicePublicKey | None = None,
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
            session_id=sid,
            now_ms=self.sessions.now(),
            expected_key=key,
        )


@router.get("/providers")
def account_providers(request: Request) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    return _response(
        {
            "turnstile": {"enabled": True, "siteKey": endpoint.turnstile_site_key},
            "github": endpoint.github_enabled,
            "linuxdo": False,
            "wechat": False,
        }
    )


@router.post("/email/register")
async def register(request: Request) -> JSONResponse:
    return await _credentials(request, RegisterBody)


@router.post("/email/login")
async def login(request: Request) -> JSONResponse:
    return await _credentials(request, LoginBody)


@router.post("/nickname")
async def update_nickname(request: Request) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        body, _source = await read_auth_request(
            request, endpoint.origin, max_body_bytes=2048
        )
        NicknameBody.model_validate_json(body)
    except AuthRequestError as error:
        return error.response()
    except ValidationError:
        return _error("INVALID_NICKNAME", 400)
    return await run_in_threadpool(_call, endpoint.set_nickname, request, body)


@router.post("/email/password-reset")
async def reset_password(request: Request) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        body, source = await read_auth_request(request, endpoint.origin)
        payload = RegisterBody.model_validate_json(body)
    except AuthRequestError as error:
        return error.response()
    except ValidationError:
        return _error("INVALID_REQUEST", 400)
    response = await run_in_threadpool(
        _call, endpoint.reset_password, request, source, payload
    )
    close_room_access = getattr(
        request.app.state, "close_room_account_generation", None
    )
    if response.status_code == 200 and close_room_access is not None:
        await close_room_access(*request.state.password_reset)
    return response


async def _credentials(request: Request, schema: type[LoginBody]) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        body, source = await read_auth_request(request, endpoint.origin)
        payload = schema.model_validate_json(body)
    except AuthRequestError as error:
        return error.response()
    except ValidationError:
        return _error("INVALID_REQUEST", 400)
    return await run_in_threadpool(
        _call, endpoint.login_or_register, request, source, body, payload
    )


@router.get("/session")
def read_session(request: Request) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    return _call(endpoint.read_session, request)


@bootstrap_router.post("/bootstrap")
async def bootstrap(request: Request) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        await read_auth_request(request, endpoint.origin)
    except AuthRequestError as error:
        return error.response()
    return await run_in_threadpool(_call, endpoint.bootstrap, request)


@router.post("/refresh")
async def refresh(request: Request) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        body, source = await read_auth_request(
            request, endpoint.origin, json_required=False
        )
    except AuthRequestError as error:
        return error.response()
    return await run_in_threadpool(_call, endpoint.refresh, request, source, body)


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    endpoint: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        await read_auth_request(request, endpoint.origin, json_required=False)
    except AuthRequestError as error:
        return error.response()
    response = await run_in_threadpool(_call, endpoint.logout, request)
    close_room_session = getattr(request.app.state, "close_room_session", None)
    if response.status_code == 200 and close_room_session is not None:
        for session_id in request.state.revoked_session_ids:
            await close_room_session(session_id)
    return response


def _call(operation: Callable[..., JSONResponse], *args: object) -> JSONResponse:
    try:
        return operation(*args)
    except (EmailAuthError, HumanCheckError, AccountSessionError) as error:
        return _error(error.code, error.status)
    except DeviceProofError as error:
        return _error(error.code, 401)
    except VerificationUnavailable:
        return _error("REDIS_UNAVAILABLE", 503)
    except PasswordVerificationBusy:
        return _error("ACCOUNT_RATE_LIMITED", 429, 1)


def account_profile_payload(profile: SessionAccountProfile) -> dict:
    account = profile.account
    return {
        "id": account.id,
        "email": account.email,
        "emailVerifiedAt": account.email_verified_at_ms,
        "nickname": account.nickname,
        "roomUserId": account.room_user_id,
        "createdAt": account.created_at_ms,
        "hasPassword": profile.has_password,
        "identities": list(profile.identities),
    }


def _metadata(session: AccountSession, now: int) -> dict:
    return {
        "sessionId": session.id,
        "deviceKeyId": session.key.key_id,
        "deviceMigrationRequired": False,
        "expiresAt": session.access_until_ms,
        "refreshExpiresAt": session.refresh_until_ms,
        "serverTime": now,
    }


def _signed_in(
    pair: SessionCredentials,
    profile: SessionAccountProfile,
    now: int,
    status: int = 200,
    secure: bool = True,
) -> JSONResponse:
    response = _response(
        {
            "ok": True,
            "account": account_profile_payload(profile),
            "session": _metadata(pair.session, now),
        },
        status,
    )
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
    return response


def _response(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=_NO_CACHE)


def _error(code: str, status: int, retry_after: int = 0) -> JSONResponse:
    response = _response(
        {
            "code": code,
            "error": _MESSAGES.get(
                code, "账户服务暂不可用" if status >= 500 else "账户请求无效"
            ),
        },
        status,
    )
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response


def normalize_nickname(value: str) -> str:
    text = value.strip()
    reserved = {
        "ai",
        "openmusic_ai",
        "openmusic ai",
        os.environ.get("WANWAN_AI_BOT_NAME", "小肥鱼").strip().lower(),
    }
    if not text or "\x00" in text or text.lower() in reserved:
        raise AccountSessionError("INVALID_NICKNAME", 400)
    clusters: list[str] = []
    current = ""
    join_next = False
    regional = 0
    for character in text:
        code = ord(character)
        is_regional = 0x1F1E6 <= code <= 0x1F1FF
        attaches = (
            not current
            or join_next
            or combining(character)
            or category(character).startswith("M")
            or 0xFE00 <= code <= 0xFE0F
            or 0x1F3FB <= code <= 0x1F3FF
            or (is_regional and regional == 1)
        )
        if attaches and current:
            current += character
        else:
            if current:
                clusters.append(current)
            current = character
        join_next = character == "\u200d"
        regional = regional + 1 if is_regional else 0
    if current:
        clusters.append(current)
    return "".join(clusters[:20])
