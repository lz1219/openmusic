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
        reserve_action: Callable[[str, str], int] | None = None,
    ) -> None:
        self._repository = repository
        self._reserve = reserve
        self._reserve_action = reserve_action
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

    def playback_command(
        self,
        room_id: str,
        member: RoomActor,
        read_only: bool,
        event: str,
        payload: object,
    ) -> tuple[dict, list[tuple[str, dict]]]:
        ack, row = self._repository.mutate_playback(
            room_id, member, read_only, event, payload
        )
        if row is None:
            return ack, []
        queue, playback = _playback_snapshot(row)
        if event in {"toggle_play", "seek"}:
            return ack, [("playback_state", playback)]
        return ack, [("queue_snapshot", queue), ("playback_state", playback)]

    def check_action_limit(self, account_id: str, event: str) -> None:
        if self._reserve_action is not None:
            self._require_quota(lambda: self._reserve_action(account_id, event))

    def _check_limit(self, account_id: str, room_id: str | None) -> None:
        self._require_quota(lambda: self._reserve(account_id, room_id))

    @staticmethod
    def _require_quota(reserve: Callable[[], int]) -> None:
        try:
            retry = reserve()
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
    queue, playback = _playback_snapshot(row)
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
            "current": queue["current"],
            "queue": queue["queue"],
            "isPlaying": row["playing"],
            "currentTime": playback["positionSec"],
            "playbackRate": 1,
            "playMode": "order",
            "neteaseFmMode": "OFF",
            "users": [
                {
                    "id": member.room_user_id,
                    "nickname": nickname,
                    "readOnly": read_only,
                    "joinedAt": playback["serverNowMs"],
                }
            ],
            "userCount": 1,
            "jumpRequests": [],
            "skipRequests": [],
        },
        "playbackState": playback,
        "messages": [],
        "chatHasMore": False,
        "socketId": member.room_user_id,
        "connectionId": sid,
        "accountNickname": member.nickname,
        "nickname": nickname,
    }


def _playback_snapshot(row: dict) -> tuple[dict, dict]:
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
            "requestedBy": row["owner_nickname"],
            "requestedById": row["owner_room_user_id"],
            "addedAt": row["created_at_ms"],
            **current,
            "queueId": track_id,
        }
    return (
        {"roomId": room_id, "current": current, "queue": row.get("queue", [])},
        {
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
    )
