from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import ValidationError

from wanwan.modules.rooms.models import (
    MAX_ROOM_POSITION_MS,
    RoomActor,
    RoomError,
    RoomTrack,
)

_MAX_QUEUE = 200
_MAX_BATCH = 100
_EVENTS = frozenset(
    {
        "add_song",
        "add_songs",
        "toggle_play",
        "seek",
        "skip_song",
        "finish_song",
        "remove_song",
        "clear_queue",
        "report_track_duration",
    }
)


@dataclass(frozen=True)
class PlaybackCommand:
    event: str
    tracks: tuple[RoomTrack, ...] = ()
    jump: bool = False
    queue_id: str | None = None
    playing: bool = False
    position_ms: int = 0
    duration_ms: int = 0


def parse_command(event: str, payload: object) -> PlaybackCommand:
    if event not in _EVENTS:
        raise _invalid()
    if payload is None and event in {"skip_song", "clear_queue"}:
        payload = {}
    if not isinstance(payload, dict):
        raise _invalid()
    if event == "add_song":
        jump = payload.get("jump", False)
        if not isinstance(jump, bool):
            raise _invalid()
        return PlaybackCommand(
            event, tracks=(_room_track(payload.get("song")),), jump=jump
        )
    if event == "add_songs":
        songs = payload.get("songs")
        if not isinstance(songs, list) or not 1 <= len(songs) <= _MAX_BATCH:
            raise _invalid(f"每批点歌限 1 至 {_MAX_BATCH} 首")
        return PlaybackCommand(event, tracks=tuple(_room_track(song) for song in songs))
    if event == "toggle_play":
        playing = payload.get("isPlaying")
        if not isinstance(playing, bool):
            raise _invalid()
        return PlaybackCommand(event, playing=playing)
    if event == "seek":
        seconds = payload.get("time")
        if (
            type(seconds) not in (int, float)
            or not 0 <= seconds <= MAX_ROOM_POSITION_MS / 1000
        ):
            raise _invalid()
        return PlaybackCommand(event, position_ms=round(seconds * 1000))
    if event in {"skip_song", "finish_song", "remove_song", "report_track_duration"}:
        queue_id = payload.get("queueId")
        if queue_id is None and event == "skip_song":
            return PlaybackCommand(event)
        if not isinstance(queue_id, str) or not 1 <= len(queue_id) <= 64:
            raise _invalid()
        if event == "report_track_duration":
            duration = payload.get("durationMs")
            if (
                type(duration) is not int
                or not 1_000 <= duration <= MAX_ROOM_POSITION_MS
            ):
                raise _invalid("歌曲时长无效")
            return PlaybackCommand(event, queue_id=queue_id, duration_ms=duration)
        return PlaybackCommand(event, queue_id=queue_id)
    return PlaybackCommand(event)


def apply_command(
    room: dict, actor: RoomActor, command: PlaybackCommand, timestamp: int
) -> tuple[dict, dict | None]:
    event = command.event
    owner = room["owner_account_id"] == actor.account_id
    owner_required = command.jump or event not in {
        "add_song",
        "add_songs",
        "remove_song",
    }
    if owner_required and not owner:
        raise _forbidden("仅房主可操作")

    queue = room["queue"]
    current = room["current_track"]
    current_id = str(room["current_queue_id"] or "")
    timestamp = max(timestamp, room["anchor_at_ms"])
    ack = {"success": True}

    if event in {"add_song", "add_songs"}:
        ack, added = _queue_additions(room, actor, command, timestamp)
        if not added:
            return ack, None
        next_queue = added + queue if command.jump else queue + added
        if current is None:
            return ack, _start_next(room, next_queue, timestamp)
        return ack, _update(room, queue=next_queue)

    if event == "remove_song":
        for index, item in enumerate(queue):
            if item["queueId"] == command.queue_id:
                if not owner and item["requestedById"] != actor.room_user_id:
                    raise _forbidden("只能删除自己点的歌")
                return ack, _update(room, queue=queue[:index] + queue[index + 1 :])
        raise RoomError("QUEUE_ITEM_NOT_FOUND", "歌曲不在队列中", 404)

    if event == "clear_queue":
        return ack, _update(room, queue=[]) if queue else None
    if current is None:
        return ack, None
    if event == "report_track_duration":
        duration = room.get("current_duration_ms")
        if command.queue_id != current_id or (
            duration is not None and abs(command.duration_ms - duration) < 50
        ):
            return ack, None
        return ack, _update(room, current_duration_ms=command.duration_ms)
    if event in {"skip_song", "finish_song"}:
        if command.queue_id is not None and command.queue_id != current_id:
            return ack, None
        return ack, _start_next(room, queue, timestamp)

    position = room["position_ms"]
    if room["playing"]:
        position = min(
            MAX_ROOM_POSITION_MS, position + timestamp - room["anchor_at_ms"]
        )
    if event == "toggle_play" and command.playing != room["playing"]:
        return ack, _update(
            room, playing=command.playing, position_ms=position, anchor_at_ms=timestamp
        )
    if event == "seek" and command.position_ms != position:
        return ack, _update(
            room, position_ms=command.position_ms, anchor_at_ms=timestamp
        )
    return ack, None


def _queue_additions(
    room: dict, actor: RoomActor, command: PlaybackCommand, timestamp: int
) -> tuple[dict, list[dict]]:
    queue = room["queue"]
    current = room["current_track"]
    existing = {(item["source"], item["id"]) for item in queue}
    if current is not None:
        existing.add((current["source"], current["id"]))
    added = []
    skipped = 0
    for track in command.tracks:
        key = (track.source, track.id)
        if key in existing:
            if command.event == "add_song":
                raise RoomError("QUEUE_DUPLICATE", "这首歌已经在歌单里啦", 409)
            skipped += 1
            continue
        existing.add(key)
        added.append(
            {
                **track.model_dump(),
                "queueId": str(uuid4()),
                "requestedBy": actor.nickname or "听众",
                "requestedById": actor.room_user_id,
                "addedAt": timestamp,
            }
        )
    waiting = len(queue) + len(added) - int(current is None and bool(added))
    if waiting > _MAX_QUEUE:
        raise RoomError("QUEUE_FULL", f"队列最多保留 {_MAX_QUEUE} 首歌", 409)
    ack = {"success": True}
    if command.event == "add_songs":
        ack.update(added=len(added), skipped=skipped, failed=0)
    return ack, added


def _start_next(room: dict, queue: list[dict], timestamp: int) -> dict:
    current = None
    current_id = None
    if queue:
        current = queue[0].copy()
        current_id = UUID(current.pop("queueId"))
    return _update(
        room,
        queue=queue[1:],
        current_track=current,
        current_queue_id=current_id,
        current_duration_ms=None,
        position_ms=0,
        anchor_at_ms=timestamp,
        playing=current is not None,
    )


def advance_due(room: dict, timestamp: int) -> dict | None:
    deadline = room.get("playback_ends_at_ms")
    if deadline is None or timestamp < deadline:
        return None
    return _start_next(room, room["queue"], timestamp)


def _update(room: dict, **changes: object) -> dict:
    return {**room, **changes, "version": room["version"] + 1}


def _room_track(value: object) -> RoomTrack:
    if not isinstance(value, dict):
        raise _invalid("歌曲参数无效")
    metadata = {
        key: value[key]
        for key in ("id", "source", "name", "artist", "album", "pic")
        if key in value
    }
    try:
        return RoomTrack.model_validate(metadata, strict=True)
    except ValidationError:
        raise _invalid("歌曲参数无效") from None


def _invalid(message: str = "播放操作参数无效") -> RoomError:
    return RoomError("INVALID_PAYLOAD", message)


def _forbidden(message: str) -> RoomError:
    return RoomError("ROOM_FORBIDDEN", message, 403)
