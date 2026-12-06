from dataclasses import dataclass
from hmac import compare_digest

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from wanwan.modules.accounts.email_code_api import AuthRequestError, read_auth_request
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.passwords import PasswordVerificationBusy
from wanwan.modules.admin.credentials import ADMIN_ENTRY_PATH
from wanwan.modules.admin.session import ADMIN_SESSION_SECONDS, COOKIE, AdminSession
from wanwan.modules.admin.station import AdminStation
from wanwan.modules.station.models import StationSelection
from wanwan.modules.station.repository import (
    StationRevisionConflict,
    StationUnavailable,
)

router = APIRouter(prefix="/api/admin")


class Credentials(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128, repr=False)


class SelectionWrite(StationSelection):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: int = Field(ge=1, le=2**53 - 1)


class GateInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    path: str = Field(max_length=65)


@dataclass(frozen=True)
class AdminEndpoint:
    sessions: AdminSession
    station: AdminStation


def _response(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(
        payload,
        status,
        headers={"Cache-Control": "no-store, private", "Vary": "Cookie"},
    )


def _error(message: str, status: int) -> JSONResponse:
    return _response({"error": message}, status)


def _endpoint(request: Request) -> AdminEndpoint:
    return request.app.state.admin_endpoint


async def _read(
    request: Request, endpoint: AdminEndpoint, limit: int, *, json_required: bool = True
):
    return await read_auth_request(
        request,
        endpoint.sessions.settings.origin,
        json_required=json_required,
        require_request_header=False,
        max_body_bytes=limit,
    )


def _is_admin(request: Request, endpoint: AdminEndpoint) -> bool:
    return endpoint.sessions.accepts(request.cookies.get(COOKIE, ""))


@router.post("/gate")
async def admin_gate(request: Request) -> JSONResponse:
    endpoint = _endpoint(request)
    entry_path = endpoint.sessions.settings.entry_path
    if not entry_path:
        return _response({"match": False})
    try:
        raw, _ = await _read(request, endpoint, 512)
        candidate = GateInput.model_validate_json(raw).path
    except AuthRequestError as error:
        return error.response()
    except ValidationError:
        return _response({"match": False})
    if not ADMIN_ENTRY_PATH.fullmatch(candidate) or not compare_digest(
        candidate, entry_path
    ):
        return _response({"match": False})
    return _response({"match": True, "workspace": "station"})


@router.post("/login")
async def login(request: Request) -> JSONResponse:
    endpoint = _endpoint(request)
    try:
        raw, source = await _read(request, endpoint, 4096)
    except AuthRequestError as error:
        return error.response()

    def authenticate() -> JSONResponse:
        try:
            if retry := endpoint.sessions.reserve_login(source):
                response = _response(
                    {"error": "登录尝试过于频繁", "retryAfterSec": retry}, 429
                )
                response.headers["Retry-After"] = str(retry)
                return response
            credentials = Credentials.model_validate_json(raw)
            if not endpoint.sessions.verify_password(
                credentials.username, credentials.password
            ):
                return _error("账号或密码错误", 403)
            endpoint.sessions.revoke(request.cookies.get(COOKIE, ""))
            token = endpoint.sessions.issue()
        except ValidationError:
            return _error("账号或密码错误", 403)
        except (VerificationUnavailable, PasswordVerificationBusy):
            return _error("后台会话暂不可用", 503)
        response = _response({"ok": True, "expiresInMs": ADMIN_SESSION_SECONDS * 1000})
        response.set_cookie(
            COOKIE,
            token,
            max_age=ADMIN_SESSION_SECONDS,
            path="/api/admin",
            secure=endpoint.sessions.settings.origin.startswith("https://"),
            httponly=True,
            samesite="strict",
        )
        return response

    return await run_in_threadpool(authenticate)


@router.get("/session")
def session(request: Request) -> JSONResponse:
    try:
        if not _is_admin(request, _endpoint(request)):
            return _error("请先登录管理后台", 401)
    except VerificationUnavailable:
        return _error("后台会话暂不可用", 503)
    return _response({"ok": True, "expiresInMs": ADMIN_SESSION_SECONDS * 1000})


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    endpoint = _endpoint(request)
    try:
        await _read(request, endpoint, 4096, json_required=False)
        await run_in_threadpool(
            endpoint.sessions.revoke, request.cookies.get(COOKIE, "")
        )
    except AuthRequestError as error:
        return error.response()
    except VerificationUnavailable:
        return _error("后台会话暂不可用", 503)
    response = _response({"ok": True})
    response.delete_cookie(
        COOKIE,
        path="/api/admin",
        secure=endpoint.sessions.settings.origin.startswith("https://"),
        httponly=True,
        samesite="strict",
    )
    return response


@router.get("/station-selection")
def get_station(request: Request) -> JSONResponse:
    endpoint = _endpoint(request)
    try:
        if not _is_admin(request, endpoint):
            return _error("请先登录管理后台", 401)
        revision, selection = endpoint.station.read()
    except (VerificationUnavailable, StationUnavailable):
        return _error("选曲服务暂不可用", 503)
    return _response({"revision": revision, **selection.model_dump()})


@router.put("/station-selection")
async def update_station(request: Request) -> JSONResponse:
    endpoint = _endpoint(request)
    try:
        raw, _ = await _read(request, endpoint, 64 * 1024)
    except AuthRequestError as error:
        return error.response()

    def apply() -> JSONResponse:
        try:
            if not _is_admin(request, endpoint):
                return _error("请先登录管理后台", 401)
            change = SelectionWrite.model_validate_json(raw)
            if any(
                "\x00" in text
                for song in change.songs
                for text in (song.name, song.artist, song.album, song.pic)
            ):
                return _error("歌曲文字包含无效字符", 400)
            selection = StationSelection(songs=change.songs)
            revision = endpoint.station.save(
                change.revision, selection, endpoint.sessions.settings.username
            )
        except ValidationError:
            return _error("选曲参数无效", 400)
        except StationRevisionConflict:
            return _error("选曲已更新，请重新读取后保存", 409)
        except (VerificationUnavailable, StationUnavailable):
            return _error("选曲服务暂不可用", 503)
        return _response({"revision": revision, **selection.model_dump()})

    return await run_in_threadpool(apply)
