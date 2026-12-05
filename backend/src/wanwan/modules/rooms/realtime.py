from asyncio import Lock
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie

import socketio
from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.types import ASGIApp, Receive, Scope, Send

from wanwan.modules.accounts.device_proof import DeviceProofError, verify_device_proof
from wanwan.modules.accounts.email_auth import EmailAccount, EmailAuthError
from wanwan.modules.accounts.session_api import ACCESS_COOKIE, AccountSessionEndpoint
from wanwan.modules.accounts.sessions import AccountSession, AccountSessionError
from wanwan.modules.rooms.models import JoinRoom, RoomActor, RoomError
from wanwan.modules.rooms.service import RoomService

_SOCKET_PATH = "/socket.io"
_AUTH_ERRORS = (AccountSessionError, DeviceProofError, EmailAuthError)


@dataclass(frozen=True)
class RealtimeIdentity:
    account_id: str
    room_user_id: str
    session_id: str
    access_token: str = field(repr=False)
    nickname: str = field(compare=False)


class RealtimeRooms:
    def __init__(self, app: FastAPI, origin: str) -> None:
        self._app = app
        self.server = socketio.AsyncServer(
            async_mode="asgi",
            async_handlers=False,
            cors_allowed_origins=[origin],
            ping_interval=10,
            ping_timeout=60,
            max_http_buffer_size=64 * 1024,
        )
        self.transport = socketio.ASGIApp(self.server)
        self.server.on("connect", self.connect)
        self.server.on("join_room", self.join_room)
        self.server.on("leave_room", self.leave_room)

    @property
    def _auth(self) -> AccountSessionEndpoint:
        return self._app.state.account_session_endpoint

    async def connect(self, sid: str, environ: dict, payload: object) -> None:
        token = _access_token(environ.get("HTTP_COOKIE", ""))
        proof = payload.get("deviceProof", "") if isinstance(payload, dict) else ""
        try:
            identity = await run_in_threadpool(self._verify, token, proof)
        except _AUTH_ERRORS as error:
            raise socketio.exceptions.ConnectionRefusedError(
                "账户会话不可用，请重新登录", {"code": error.code}
            ) from None
        await self.server.save_session(sid, {"identity": identity, "room_lock": Lock()})

    def _verify(self, token: str, proof: object) -> RealtimeIdentity:
        sessions = self._auth.sessions
        session = sessions.inspect(token)
        if session is None:
            raise AccountSessionError("ACCOUNT_AUTH_REQUIRED")
        if not isinstance(proof, str):
            raise DeviceProofError()
        verified = verify_device_proof(
            proof,
            method="SOCKET",
            request_target=_SOCKET_PATH,
            body=b"",
            session_id=session.id,
            now_ms=sessions.now(),
            expected_key=session.key,
        )
        sessions.authorize(session, token, verified)
        return self._identity(session, token)

    def _identity(self, session: AccountSession, token: str) -> RealtimeIdentity:
        profile = self._auth.find_profile(session.account_id)
        if profile is None or not profile.account.room_user_id:
            raise AccountSessionError("ACCOUNT_IDENTITY_MISMATCH")
        account: EmailAccount = profile.account
        return RealtimeIdentity(
            account.id, account.room_user_id, session.id, token, account.nickname
        )

    async def authorized(self, sid: str) -> RealtimeIdentity:
        current = await self._connected_session(sid)
        identity: RealtimeIdentity = current["identity"]
        return await run_in_threadpool(self._revalidate, identity)

    async def _connected_session(self, sid: str) -> dict:
        if not self.server.manager.is_connected(sid, "/"):
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        try:
            return await self.server.get_session(sid)
        except KeyError:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID") from None

    def _revalidate(self, identity: RealtimeIdentity) -> RealtimeIdentity:
        session = self._auth.sessions.inspect(identity.access_token)
        if session is None:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        current = self._identity(session, identity.access_token)
        if current != identity:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        return current

    async def join_room(self, sid: str, payload: object = None) -> dict:
        try:
            session = await self._connected_session(sid)
            async with session["room_lock"]:
                return await self._join_room(sid, payload)
        except _AUTH_ERRORS as error:
            return {
                "success": False,
                "code": error.code,
                "error": "账户会话不可用",
                "needsSession": True,
            }

    async def _join_room(self, sid: str, payload: object) -> dict:
        identity = await self.authorized(sid)
        service: RoomService | None = getattr(self._app.state, "room_service", None)
        if service is None:
            return {"success": False, "code": "ROOM_NOT_FOUND", "error": "房间不存在"}
        try:
            entry = JoinRoom.model_validate(payload)
            actor = RoomActor(
                identity.account_id, identity.room_user_id, identity.nickname
            )
            response = await run_in_threadpool(service.join, actor, entry, sid)
        except ValidationError:
            return {
                "success": False,
                "code": "ROOM_INPUT_INVALID",
                "error": "房间信息无效",
            }
        except RoomError as error:
            failure = {"success": False, "code": error.code, "error": str(error)}
            if error.code in {"ROOM_PASSWORD_REQUIRED", "ROOM_PASSWORD_INCORRECT"}:
                failure["needsPassword"] = True
            if error.retry_after:
                failure["retryAfterSec"] = error.retry_after
            return failure
        next_group = "room:" + entry.room_id
        await run_in_threadpool(self._revalidate, identity)
        state = await self._connected_session(sid)
        current_group = state.get("room")
        if current_group != next_group:
            await self.server.enter_room(sid, next_group)
            if current_group:
                await self.server.leave_room(sid, current_group)
            state["room"] = next_group
        return response

    async def leave_room(self, sid: str, _payload: object = None) -> dict:
        try:
            session = await self._connected_session(sid)
            async with session["room_lock"]:
                state = await self._connected_session(sid)
                group = state.pop("room", None)
                if group:
                    await self.server.leave_room(sid, group)
                await self.authorized(sid)
        except _AUTH_ERRORS as error:
            return {"success": False, "code": error.code, "error": "账户会话不可用"}
        return {"success": True}


class RealtimeDispatcher:
    def __init__(self, app: ASGIApp, transport: ASGIApp, origin: str) -> None:
        self._app = app
        self._transport = transport
        self._origin = origin.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"} or scope["path"] not in {
            _SOCKET_PATH,
            _SOCKET_PATH + "/",
        }:
            await self._app(scope, receive, send)
            return

        origins = [value for name, value in scope["headers"] if name == b"origin"]
        if (origins and origins != [self._origin]) or (
            b"sec-fetch-site",
            b"cross-site",
        ) in scope["headers"]:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await JSONResponse({"code": "ACCOUNT_CSRF_REJECTED"}, status_code=403)(
                    scope, receive, send
                )
            return
        await self._transport(scope, receive, send)


def _access_token(raw: str) -> str:
    cookies = SimpleCookie()
    try:
        cookies.load(raw)
    except CookieError:
        return ""
    entry = cookies.get(ACCESS_COOKIE)
    return entry.value if entry is not None else ""
