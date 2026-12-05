from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from secrets import token_bytes
from threading import BoundedSemaphore

from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.rooms.models import (
    MAX_ROOM_POSITION_MS,
    CreateRoom,
    JoinRoom,
    RoomActor,
    RoomError,
    now_ms,
)
from wanwan.modules.rooms.repository import RoomRepository

_SALT_SIZE = 16
_PASSWORD_ROUNDS = 600_000
_MAX_PASSWORD_WORKERS = 2


class RoomService:
    def __init__(
        self,
        repository: RoomRepository,
        reserve: Callable[[str, str | None], int],
    ) -> None:
        self._repository = repository
        self._reserve = reserve
        self._password_slots = BoundedSemaphore(_MAX_PASSWORD_WORKERS)

    def create(self, account_id: str, room: CreateRoom) -> dict:
        digest = None
        if room.password:
            with self._password_slot():
                self._check_limit(account_id, None)
                salt = token_bytes(_SALT_SIZE)
                digest = salt + _password_key(room.password, salt)
        else:
            self._check_limit(account_id, None)
        return self._repository.create(account_id, room, digest)

    def check(self, room_id: str) -> dict:
        row = self._repository.read(room_id)
        return {
            "name": row["name"],
            "hasPassword": row["password_digest"] is not None,
            "isLocked": False,
        }

    def join(self, member: RoomActor, entry: JoinRoom, sid: str) -> dict:
        row = self._repository.read(entry.room_id)
        digest = row["password_digest"]
        if digest is not None and member.account_id != row["owner_account_id"]:
            if not entry.password:
                raise RoomError("ROOM_PASSWORD_REQUIRED", "请输入房间密码", 403)
            with self._password_slot():
                self._check_limit(member.account_id, entry.room_id)
                key = _password_key(entry.password, digest[:_SALT_SIZE])
            if not compare_digest(key, digest[_SALT_SIZE:]):
                raise RoomError("ROOM_PASSWORD_INCORRECT", "密码错误", 403)
        return _snapshot(row, member, sid, entry.read_only)

    def read_snapshot(self, member: RoomActor, entry: JoinRoom, sid: str) -> dict:
        return _snapshot(
            self._repository.read(entry.room_id), member, sid, entry.read_only
        )

    def _check_limit(self, account_id: str, room_id: str | None) -> None:
        try:
            retry = self._reserve(account_id, room_id)
        except VerificationUnavailable:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
        if retry:
            raise RoomError(
                "ROOM_RATE_LIMITED", "操作过于频繁，请稍后重试", 429, retry_after=retry
            )

    @contextmanager
    def _password_slot(self) -> Iterator[None]:
        if not self._password_slots.acquire(blocking=False):
            raise RoomError("ROOM_BUSY", "房间暂时繁忙，请稍后重试", 503, retry_after=1)
        try:
            yield
        finally:
            self._password_slots.release()


def _password_key(password: str, salt: bytes) -> bytes:
    return pbkdf2_hmac("sha256", password.encode(), salt, _PASSWORD_ROUNDS)


def _snapshot(row: dict, member: RoomActor, sid: str, read_only: bool) -> dict:
    owner = row["owner_room_user_id"]
    room_id = row["id"]
    playing = row["playing"]
    now = now_ms()
    anchor_at = row["anchor_at_ms"]
    position = row["position_ms"]
    if playing:
        position = min(MAX_ROOM_POSITION_MS, position + max(0, now - anchor_at))
    position_seconds = position / 1000
    current = row["current_track"]
    track_id = str(row["current_queue_id"] or "")
    if current is not None:
        current = {
            **current,
            "queueId": track_id,
            "requestedBy": row["owner_nickname"],
            "requestedById": owner,
            "addedAt": row["created_at_ms"],
        }
    nickname = member.nickname or "听众"
    return {
        "success": True,
        "room": {
            "id": room_id,
            "name": row["name"],
            "ownerId": owner,
            "creatorId": owner,
            "adminIds": [],
            "autoPromotedAdminIds": [],
            "hasPassword": row["password_digest"] is not None,
            "isLocked": False,
            "current": current,
            "queue": [],
            "isPlaying": playing,
            "currentTime": position_seconds,
            "playbackRate": 1,
            "playMode": "order",
            "neteaseFmMode": "OFF",
            "users": [
                {
                    "id": member.room_user_id,
                    "nickname": nickname,
                    "readOnly": read_only,
                    "joinedAt": now,
                }
            ],
            "userCount": 1,
            "jumpRequests": [],
            "skipRequests": [],
        },
        "playbackState": {
            "roomId": room_id,
            "version": row["version"],
            "trackId": track_id,
            "positionSec": position_seconds,
            "currentTime": position_seconds,
            "durationSec": 0,
            "status": "playing" if playing else "paused",
            "serverNowMs": now,
            "startedAt": max(0, now - position) if playing else 0,
            "updatedAt": anchor_at,
            "playbackRate": 1,
        },
        "messages": [],
        "chatHasMore": False,
        "socketId": member.room_user_id,
        "connectionId": sid,
        "accountNickname": member.nickname,
        "nickname": nickname,
    }
