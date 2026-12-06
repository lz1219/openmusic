from asyncio import CancelledError, Event, Lock, Task, create_task, sleep
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
from http.cookies import CookieError, SimpleCookie
from logging import getLogger
from time import monotonic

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
from wanwan.modules.rooms.chat import RoomChat
from wanwan.modules.rooms.event_delivery import RoomEventDelivery, RoomFrames
from wanwan.modules.rooms.models import JoinRoom, RoomActor, RoomError, now_ms
from wanwan.modules.rooms.presence import RoomPresence, visible_users
from wanwan.modules.rooms.presence_store import PresenceConnection
from wanwan.modules.rooms.service import RoomService

_SOCKET_PATH = "/socket.io"
_AUTH_ERRORS = (AccountSessionError, DeviceProofError, EmailAuthError)
_LOG = getLogger(__name__)
_RENEW_INTERVAL_MS = 15_000
_REAP_BATCH = 32
_ROOM_COMMANDS = (
    "add_song",
    "add_songs",
    "toggle_play",
    "seek",
    "skip_song",
    "finish_song",
    "report_track_duration",
    "remove_song",
    "clear_queue",
    "set_room_lock",
    "send_chat",
    "load_chat_history",
)


@dataclass(frozen=True)
class RealtimeIdentity:
    account_id: str
    room_user_id: str
    session_id: str
    access_token: str = field(repr=False)
    nickname: str = field(compare=False)
    generation: int = 0


@dataclass
class LiveRoomConnection:
    room_id: str
    record: PresenceConnection
    lock: Lock
    identity: RealtimeIdentity
    public_room: bool | None = None


@dataclass(frozen=True)
class PendingDeparture:
    live: LiveRoomConnection
    grace: bool
    departed_at_ms: int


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
        self.server.on("disconnect", self.disconnect)
        for event in _ROOM_COMMANDS:
            self.server.on(event, partial(self.room_command, event))
        self._live: dict[str, LiveRoomConnection] = {}
        self._pending: dict[tuple[str, str], PendingDeparture] = {}
        self._presence_packets: dict[
            str, tuple[list[dict], dict[str, LiveRoomConnection]]
        ] = {}
        self._presence_ready = Event()
        self._tasks: list[Task] = []
        self._delivery = RoomEventDelivery()

    @property
    def _auth(self) -> AccountSessionEndpoint:
        return self._app.state.account_session_endpoint

    @property
    def _presence(self) -> RoomPresence | None:
        return getattr(self._app.state, "room_presence", None)

    @property
    def _chat(self) -> RoomChat | None:
        return getattr(self._app.state, "room_chat", None)

    def start(self) -> None:
        if self._presence is not None:
            self._tasks = [
                create_task(self._reap_rooms()),
                create_task(self._renew_sessions()),
                create_task(self._send_presence()),
                create_task(self._delivery.run()),
                create_task(self._advance_playback()),
            ]

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with suppress(CancelledError):
                await task
        await self.server.shutdown()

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
        profile = self._auth.profile_for_session(session)
        if profile is None:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")
        if not profile.account.room_user_id:
            raise AccountSessionError("ACCOUNT_IDENTITY_MISMATCH")
        account: EmailAccount = profile.account
        return RealtimeIdentity(
            account.id,
            account.room_user_id,
            session.id,
            token,
            account.nickname,
            session.generation,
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
            if self._presence is not None:
                return await self._join_with_presence(
                    sid, service, identity, actor, entry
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

    async def _join_with_presence(
        self,
        sid: str,
        service: RoomService,
        identity: RealtimeIdentity,
        actor: RoomActor,
        entry: JoinRoom,
    ) -> dict:
        presence = self._presence
        assert presence is not None
        room_id = entry.room_id
        group = "room:" + room_id
        previous = self._live.get(sid)
        async with presence.lock(room_id):
            for pending in tuple(self._pending.values()):
                if (
                    pending.live.room_id == room_id
                    and pending.live.record.user_id == actor.room_user_id
                    and not pending.grace
                ):
                    await self._finish_departure_locked(presence, pending)
            records = await run_in_threadpool(presence.reconcile, room_id)
            await self._unsubscribe_expired(room_id)
            response = await run_in_threadpool(service.join, actor, entry, sid)
            await run_in_threadpool(self._revalidate, identity)
            if any(record.expires_at_ms <= now_ms() for record in records):
                records = await run_in_threadpool(presence.reconcile, room_id)
                response = await run_in_threadpool(
                    service.read_snapshot, actor, entry, sid
                )
            chat = self._chat
            not_before = (
                await run_in_threadpool(chat.visibility_start, room_id)
                if chat is not None
                and not any(record.user_id == actor.room_user_id for record in records)
                else 0
            )
            state = await self._connected_session(sid)
            await self.server.enter_room(sid, group)
            public_room = not response["room"].get("isLocked") and not response[
                "room"
            ].get("hasPassword")
            try:
                connection, users = await run_in_threadpool(
                    presence.register,
                    room_id,
                    sid,
                    actor,
                    entry.read_only,
                    records,
                    not_before,
                    public_room=public_room,
                )
                try:
                    if chat is not None:
                        history = await run_in_threadpool(
                            chat.history, room_id, connection.joined_at_ms
                        )
                        response["messages"] = history["messages"]
                        response["chatHasMore"] = history["hasMore"]
                    await run_in_threadpool(self._require_access, identity)
                    await self._connected_session(sid)
                except (AccountSessionError, RoomError):
                    # Roll back the unacknowledged registration without leaving the old room.
                    if previous is not None and previous.room_id == room_id:
                        await run_in_threadpool(
                            presence.store.put, room_id, previous.record
                        )
                    else:
                        await run_in_threadpool(
                            presence.store.remove, room_id, connection.sid
                        )
                    raise
            except (RoomError, AccountSessionError):
                if previous is None or previous.room_id != room_id:
                    await self.server.leave_room(sid, group)
                raise
            if previous is not None and previous.room_id != room_id:
                await self.server.leave_room(sid, "room:" + previous.room_id)
                self._schedule_departure(previous, grace=False)
            self._live[sid] = LiveRoomConnection(
                room_id, connection, state["room_lock"], identity, public_room
            )
            self._pending.pop((room_id, sid), None)
            state["room"] = group
            response["room"].update(users=users, userCount=len(users))
            self._queue_presence(room_id, users, skip_sid=sid)
        return response

    async def room_command(self, event: str, sid: str, payload: object = None) -> dict:
        service: RoomService | None = getattr(self._app.state, "room_service", None)
        presence = self._presence
        if service is None or presence is None:
            return {"success": False, "code": "ROOM_NOT_JOINED", "error": "未加入房间"}
        try:
            session = await self._connected_session(sid)
            async with session["room_lock"]:
                live = self._live.get(sid)
                if live is None:
                    raise RoomError("ROOM_NOT_JOINED", "未加入房间", 403)
                async with presence.lock(live.room_id):
                    identity = await self.authorized(sid)
                    actor = RoomActor(
                        identity.account_id, identity.room_user_id, identity.nickname
                    )
                    if live.record.read_only and event != "load_chat_history":
                        raise RoomError("ROOM_READ_ONLY", "只读成员无法执行此操作", 403)
                    await run_in_threadpool(
                        service.check_action_limit, actor.account_id, event
                    )
                    await run_in_threadpool(self._require_access, identity)
                    await self._connected_session(sid)
                    if (
                        self._live.get(sid) is not live
                        or live.record.expires_at_ms <= now_ms()
                    ):
                        raise RoomError("ROOM_NOT_JOINED", "未加入房间", 403)
                    if event == "load_chat_history":
                        chat = self._chat
                        if chat is None:
                            raise RoomError(
                                "ROOM_CHAT_UNAVAILABLE", "聊天暂不可用", 503
                            )
                        return await run_in_threadpool(
                            chat.history,
                            live.room_id,
                            live.record.joined_at_ms,
                            payload,
                        )
                    return await self._commit_command(
                        event, live, actor, service, payload
                    )
        except _AUTH_ERRORS as error:
            return {"success": False, "code": error.code, "error": "账户会话不可用"}
        except RoomError as error:
            failure = {"success": False, "code": error.code, "error": str(error)}
            if error.retry_after:
                failure["retryAfterSec"] = error.retry_after
            return failure

    async def _commit_command(
        self,
        event: str,
        live: LiveRoomConnection,
        actor: RoomActor,
        service: RoomService,
        payload: object,
    ) -> dict:
        room_id = live.room_id
        recipients = self._room_recipients(room_id)
        with self._delivery.reserve(
            partial(self._deliver_frames, recipients)
        ) as publish:
            if event == "set_room_lock":
                access = await run_in_threadpool(
                    service.set_lock, room_id, actor, payload
                )
                public_room = not access["isLocked"] and not access["hasPassword"]
                for other in recipients.values():
                    other.public_room = public_room
                try:
                    presence = self._presence
                    assert presence is not None
                    await run_in_threadpool(
                        presence.store.set_public, room_id, public_room
                    )
                except RoomError:
                    _LOG.warning(
                        "Room lobby visibility will be repaired when its connection leases renew"
                    )
                publish([("room_access_update", access)])
                return {"success": True, "access": access}
            if event == "send_chat":
                chat = self._chat
                if chat is None:
                    raise RoomError("ROOM_CHAT_UNAVAILABLE", "聊天暂不可用", 503)
                message = await run_in_threadpool(
                    chat.send,
                    room_id,
                    actor,
                    live.record.joined_at_ms,
                    live.record.read_only,
                    payload,
                    delivery_floor_ms=max(
                        other.record.joined_at_ms for other in recipients.values()
                    )
                    if recipients
                    else live.record.joined_at_ms,
                )
                packet = {**message, "roomId": room_id}
                publish([("chat_message", packet)])
                return {"success": True, "message": packet}
            ack, frames = await run_in_threadpool(
                service.playback_command,
                room_id,
                actor,
                live.record.read_only,
                event,
                payload,
            )
            publish(frames)
            return ack

    async def leave_room(self, sid: str, _payload: object = None) -> dict:
        try:
            session = await self._connected_session(sid)
            async with session["room_lock"]:
                state = await self._connected_session(sid)
                group = state.pop("room", None)
                if group:
                    await self.server.leave_room(sid, group)
                live = self._live.pop(sid, None)
                if live is not None:
                    self._schedule_departure(live, grace=False)
                for pending in tuple(self._pending.values()):
                    if pending.live.record.sid == sid:
                        await self._finish_departure(pending)
                await self.authorized(sid)
        except _AUTH_ERRORS as error:
            return {"success": False, "code": error.code, "error": "账户会话不可用"}
        except RoomError as error:
            return {"success": False, "code": error.code, "error": str(error)}
        return {"success": True}

    async def disconnect(self, sid: str, _reason: str) -> None:
        live = self._live.get(sid)
        if live is None:
            return
        async with live.lock:
            live = self._live.pop(sid, None)
            if live is not None:
                self._schedule_departure(live, grace=True)

    async def close_account_session(self, session_id: str) -> None:
        await self._close_connections(
            lambda identity: identity.session_id == session_id
        )

    async def close_account_generation(self, account_id: str, generation: int) -> None:
        await self._close_connections(
            lambda identity: (
                identity.account_id == account_id and identity.generation < generation
            )
        )

    async def _close_connections(
        self, revoked: Callable[[RealtimeIdentity], bool]
    ) -> None:
        for sid, live in tuple(self._live.items()):
            if not revoked(live.identity):
                continue
            async with live.lock:
                current = self._live.get(sid)
                if current is not live or not revoked(current.identity):
                    continue
                del self._live[sid]
                await self.server.leave_room(sid, "room:" + current.room_id)
                self._schedule_departure(current, grace=False)
            await self.server.disconnect(sid)

    def _schedule_departure(self, live: LiveRoomConnection, *, grace: bool) -> None:
        key = live.room_id, live.record.sid
        self._pending.setdefault(key, PendingDeparture(live, grace, now_ms()))

    async def _finish_departure(self, pending: PendingDeparture) -> None:
        presence = self._presence
        assert presence is not None
        async with presence.lock(pending.live.room_id):
            await self._finish_departure_locked(presence, pending)

    async def _finish_departure_locked(
        self, presence: RoomPresence, pending: PendingDeparture
    ) -> None:
        live = pending.live
        key = live.room_id, live.record.sid
        if self._pending.get(key) is not pending:
            return
        users = await run_in_threadpool(
            presence.depart,
            live.room_id,
            live.record,
            grace=pending.grace,
            departed_at_ms=pending.departed_at_ms,
        )
        del self._pending[key]
        await self._unsubscribe_expired(live.room_id)
        self._queue_presence(live.room_id, users)

    def _queue_presence(
        self, room_id: str, users: list[dict], *, skip_sid: str | None = None
    ) -> None:
        self._presence_packets[room_id] = (
            users,
            self._room_recipients(room_id, skip_sid),
        )
        self._presence_ready.set()

    def _room_recipients(
        self, room_id: str, skip_sid: str | None = None
    ) -> dict[str, LiveRoomConnection]:
        return {
            sid: live
            for sid, _ in self.server.manager.get_participants("/", "room:" + room_id)
            if sid != skip_sid
            and (live := self._live.get(sid)) is not None
            and live.room_id == room_id
        }

    async def _deliver_frames(
        self, enrolled: dict[str, LiveRoomConnection], frames: RoomFrames
    ) -> None:
        for event, packet in frames:
            candidates = enrolled
            quote = None
            if event == "chat_message":
                candidates = {
                    sid: live
                    for sid, live in enrolled.items()
                    if live.record.joined_at_ms <= packet["timestamp"]
                }
                quote = packet.get("replyTo")
            if quote is not None:
                boundary = quote["timestamp"]
                hidden = {
                    sid: live
                    for sid, live in candidates.items()
                    if live.record.joined_at_ms > boundary
                }
                visible = {
                    sid: live for sid, live in candidates.items() if sid not in hidden
                }
                recipients = self._eligible_sids(visible)
                if recipients:
                    await self.server.emit(event, packet, to=recipients)
                recipients = self._eligible_sids(hidden)
                if recipients:
                    await self.server.emit(
                        event, {**packet, "replyTo": None}, to=recipients
                    )
                continue
            recipients = self._eligible_sids(candidates)
            if recipients:
                await self.server.emit(event, packet, to=recipients)

    def _eligible_sids(self, enrolled: dict[str, LiveRoomConnection]) -> list[str]:
        now = now_ms()
        return [
            sid
            for sid, live in enrolled.items()
            if self._live.get(sid) is live and now < live.record.expires_at_ms
        ]

    async def _send_presence(self) -> None:
        while True:
            await self._presence_ready.wait()
            while self._presence_packets:
                room_id = next(iter(self._presence_packets))
                users, enrolled = self._presence_packets.pop(room_id)
                packet = {"id": room_id, "users": users, "userCount": len(users)}
                await self._deliver_frames(enrolled, [("presence_update", packet)])
            self._presence_ready.clear()

    async def _reap_rooms(self) -> None:
        presence = self._presence
        assert presence is not None
        while True:
            await sleep(1)
            try:
                for pending in tuple(self._pending.values())[:_REAP_BATCH]:
                    try:
                        await self._finish_departure(pending)
                    except RoomError:
                        key = pending.live.room_id, pending.live.record.sid
                        if self._pending.get(key) is pending:
                            self._pending[key] = self._pending.pop(key)
                        break
                room_ids = await run_in_threadpool(
                    presence.store.due_rooms, now_ms(), _REAP_BATCH
                )
                sweep_until = monotonic() + 1
                for room_id in room_ids:
                    if monotonic() > sweep_until:
                        break
                    async with presence.lock(room_id):
                        try:
                            records = await run_in_threadpool(
                                presence.reconcile, room_id
                            )
                        except RoomError:
                            await run_in_threadpool(
                                presence.store.defer_room, room_id, now_ms() + 5_000
                            )
                            continue
                        if not records:
                            await run_in_threadpool(presence.store.clear_empty, room_id)
                        await self._unsubscribe_expired(room_id)
                        self._queue_presence(room_id, visible_users(records))
            except RoomError:
                _LOG.warning(
                    "Room presence maintenance deferred until storage is available"
                )

    async def _advance_playback(self) -> None:
        presence = self._presence
        assert presence is not None
        while True:
            await sleep(1)
            service: RoomService | None = getattr(self._app.state, "room_service", None)
            timestamp = now_ms()
            room_ids = {
                live.room_id
                for live in self._live.values()
                if live.record.expires_at_ms > timestamp
            }
            if service is None or not room_ids:
                continue
            try:
                due = await run_in_threadpool(
                    service.due_rooms, room_ids, timestamp, _REAP_BATCH
                )
            except RoomError:
                _LOG.warning(
                    "Room automatic playback checks deferred until storage is available"
                )
                continue
            for room_id in due:
                async with presence.lock(room_id):
                    recipients = self._room_recipients(room_id)
                    if not self._eligible_sids(recipients):
                        continue
                    try:
                        with self._delivery.reserve(
                            partial(self._deliver_frames, recipients)
                        ) as publish:
                            publish(
                                await run_in_threadpool(service.advance_due, room_id)
                            )
                    except RoomError as error:
                        if error.status != 404:
                            _LOG.warning("Room automatic playback advance deferred")

    async def _unsubscribe_expired(self, room_id: str) -> None:
        group = "room:" + room_id
        participants = tuple(self.server.manager.get_participants("/", group))
        current = now_ms()
        for sid, _ in participants:
            live = self._live.get(sid)
            if (
                live is not None
                and live.room_id == room_id
                and live.record.expires_at_ms <= current
            ):
                del self._live[sid]
                await self.server.leave_room(sid, group)

    async def _renew_sessions(self) -> None:
        while True:
            await sleep(_RENEW_INTERVAL_MS / 1000)
            for sid in tuple(self._live):
                try:
                    await self._renew(sid)
                except (AccountSessionError, RoomError):
                    _LOG.warning(
                        "Room presence renewal deferred until storage is available"
                    )

    def _require_access(self, identity: RealtimeIdentity) -> None:
        if self._auth.sessions.inspect(identity.access_token) is None:
            raise AccountSessionError("ACCOUNT_SESSION_INVALID")

    async def _renew(self, sid: str) -> None:
        live = self._live.get(sid)
        presence = self._presence
        if live is None or presence is None or live.lock.locked():
            return
        async with live.lock:
            live = self._live.get(sid)
            if live is None or not self.server.manager.is_connected(sid, "/"):
                return
            try:
                await run_in_threadpool(self._require_access, live.identity)
            except AccountSessionError as error:
                if error.code != "ACCOUNT_SESSION_INVALID":
                    raise
                valid = False
            else:
                valid = True
            if self._live.get(sid) is not live:
                return
            if valid:
                room_lock = presence.lock(live.room_id)
                if room_lock.locked():
                    return
                async with room_lock:
                    renewed = await run_in_threadpool(
                        presence.renew,
                        live.room_id,
                        live.record,
                        public_room=live.public_room,
                    )
                if renewed is not None:
                    live.record = renewed
                    return
            self._live.pop(sid, None)
            await self.server.leave_room(sid, "room:" + live.room_id)
            self._schedule_departure(live, grace=False)
        await self.server.disconnect(sid)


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
