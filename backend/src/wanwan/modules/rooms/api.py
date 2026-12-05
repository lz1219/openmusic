from typing import Annotated

from fastapi import APIRouter, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from wanwan.modules.accounts.device_proof import DeviceProofError
from wanwan.modules.accounts.email_auth import EmailAuthError
from wanwan.modules.accounts.email_code_api import AuthRequestError, read_auth_request
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.session_api import ACCESS_COOKIE, AccountSessionEndpoint
from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.rooms.lobby import RoomLobby
from wanwan.modules.rooms.models import CreateRoom, RoomError
from wanwan.modules.rooms.service import RoomService

router = APIRouter(prefix="/api/rooms")
_PRIVATE_HEADERS = {"Cache-Control": "no-store, private", "Vary": "Cookie"}


@router.get("")
def list_rooms(request: Request) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        _check_lobby_quota(
            request, request.client.host if request.client else "unknown", False
        )
        session = auth.sessions.inspect(request.cookies.get(ACCESS_COOKIE, ""))
        viewer = session.account_id if session is not None else None
        rooms = _lobby(request).list_rooms(viewer)
    except AccountSessionError as error:
        return _auth_error(error)
    except RoomError as error:
        return _room_error(error)
    return JSONResponse(rooms, headers=_PRIVATE_HEADERS)


@router.get("/random-match")
def random_room(request: Request) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    try:
        account_id = auth.require_signed_account(request, b"")
        _check_lobby_quota(request, account_id, True)
        room = _lobby(request).random_room(account_id)
    except (AccountSessionError, DeviceProofError, EmailAuthError) as error:
        return _auth_error(error)
    except RoomError as error:
        return _room_error(error)
    return JSONResponse(room, headers=_PRIVATE_HEADERS)


def _lobby(request: Request) -> RoomLobby:
    lobby: RoomLobby | None = getattr(request.app.state, "room_lobby", None)
    if lobby is None:
        raise RoomError("LOBBY_UNAVAILABLE", "大厅暂时不可用", 503)
    return lobby


def _check_lobby_quota(request: Request, principal: str, random_match: bool) -> None:
    reserve = getattr(request.app.state, "room_lobby_limit", None)
    if reserve is None:
        return
    try:
        retry_after = reserve(principal, random_match)
    except VerificationUnavailable:
        raise RoomError("LOBBY_UNAVAILABLE", "大厅暂时不可用", 503) from None
    if retry_after:
        raise RoomError(
            "LOBBY_RATE_LIMITED",
            "操作过于频繁，请稍后重试",
            429,
            retry_after=retry_after,
        )


@router.get("/{room_id}")
def check_room(
    request: Request,
    room_id: Annotated[str, Path(pattern=r"^[A-Z0-9]{6}$")],
) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    service: RoomService = request.app.state.room_service
    try:
        auth.require_signed_account(request, b"")
        result = service.check(room_id)
    except (AccountSessionError, DeviceProofError, EmailAuthError) as error:
        return _auth_error(error)
    except RoomError as error:
        return _room_error(error)
    return JSONResponse(result, headers=_PRIVATE_HEADERS)


@router.post("")
async def create_room(request: Request) -> JSONResponse:
    auth: AccountSessionEndpoint = request.app.state.account_session_endpoint
    service: RoomService = request.app.state.room_service

    def apply(body: bytes) -> dict:
        account_id = auth.require_signed_account(request, body)
        return service.create(account_id, CreateRoom.model_validate_json(body))

    try:
        body, _ = await read_auth_request(request, auth.origin, max_body_bytes=8192)
        result = await run_in_threadpool(apply, body)
    except AuthRequestError as error:
        return error.response()
    except (AccountSessionError, DeviceProofError, EmailAuthError) as error:
        return _auth_error(error)
    except ValidationError:
        return JSONResponse(
            {"code": "ROOM_INPUT_INVALID", "error": "房间名称、密码或共听曲目无效"},
            400,
            _PRIVATE_HEADERS,
        )
    except RoomError as error:
        return _room_error(error)
    return JSONResponse(result, headers=_PRIVATE_HEADERS)


def _auth_error(
    error: AccountSessionError | DeviceProofError | EmailAuthError,
) -> JSONResponse:
    status = 401 if isinstance(error, DeviceProofError) else error.status
    return JSONResponse(
        {"code": error.code, "error": "账户会话不可用"}, status, _PRIVATE_HEADERS
    )


def _room_error(error: RoomError) -> JSONResponse:
    headers = dict(_PRIVATE_HEADERS)
    payload: dict[str, str | int] = {"code": error.code, "error": str(error)}
    if error.retry_after:
        headers["Retry-After"] = str(error.retry_after)
        payload["retryAfterSec"] = error.retry_after
    return JSONResponse(payload, error.status, headers)
