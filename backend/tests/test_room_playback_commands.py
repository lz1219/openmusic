from uuid import uuid4

import pytest

from wanwan.modules.rooms.models import RoomActor, RoomError
from wanwan.modules.rooms.playback_commands import (
    advance_due,
    apply_command,
    parse_command,
)
from wanwan.modules.rooms.repository import RoomRepository, _write_playback

_OWNER = RoomActor("owner-account", "owner-room-user", "房主")
_MEMBER = RoomActor("member-account", "member-room-user", "点歌人")


@pytest.fixture
def room():
    return {
        "owner_account_id": _OWNER.account_id,
        "current_track": None,
        "current_queue_id": None,
        "queue": [],
        "version": 1,
        "playing": False,
        "position_ms": 0,
        "anchor_at_ms": 1000,
    }


def _song(song_id):
    return {"id": str(song_id), "name": f"Track {song_id}", "source": "netease"}


def _apply(room, event, payload, actor=_OWNER, timestamp=2000):
    return apply_command(room, actor, parse_command(event, payload), timestamp)


def test_fifo_jump_and_first_song_starts_with_server_request_metadata(room):
    song = {
        **_song(1),
        "url": "https://example.invalid/audio",
        "pic": "https://img.gtimg.com/cover",
        "duration": 1,
        "lrc": "client lyrics",
        "requestedBy": "房主",
        "requestedById": _OWNER.room_user_id,
        "addedAt": 1,
        "queueId": "client-id",
    }
    unsafe_cover = {**_song(2), "pic": "https://example.invalid/cover"}
    ack, started = _apply(room, "add_songs", {"songs": [song, unsafe_cover]}, _MEMBER)
    assert ack == {"success": True, "added": 2, "skipped": 0, "failed": 0}
    assert started["playing"] and started["version"] == 2
    assert started["position_ms"] == 0 and started["anchor_at_ms"] == 2000
    assert str(started["current_queue_id"]) != "client-id"
    assert started["current_track"] == {
        **_song(1),
        "artist": "未知歌手",
        "album": "",
        "pic": "https://img.gtimg.com/cover",
        "requestedBy": _MEMBER.nickname,
        "requestedById": _MEMBER.room_user_id,
        "addedAt": 2000,
    }
    waiting = started["queue"][0]
    assert waiting["pic"] == ""
    _, jumped = _apply(started, "add_song", {"song": _song(3), "jump": True})
    assert [track["id"] for track in jumped["queue"]] == ["3", "2"]
    assert jumped["current_queue_id"] == started["current_queue_id"]
    _, next_room = _apply(jumped, "skip_song", {"reason": "manual"})
    assert next_room["current_track"]["id"] == "3"
    _, next_room = _apply(next_room, "skip_song", {})
    assert str(next_room["current_queue_id"]) == waiting["queueId"]
    assert next_room["current_track"]["requestedById"] == _MEMBER.room_user_id


def test_seek_pause_resume_and_stale_completion(room):
    _, started = _apply(room, "add_songs", {"songs": [_song(1), _song(2)]})
    _, seeked = _apply(started, "seek", {"time": 12.125}, timestamp=2500)
    _, paused = _apply(seeked, "toggle_play", {"isPlaying": False}, timestamp=3500)
    assert (paused["position_ms"], paused["anchor_at_ms"], paused["playing"]) == (
        13_125,
        3500,
        False,
    )
    assert _apply(paused, "toggle_play", {"isPlaying": False}) == (
        {"success": True},
        None,
    )
    assert _apply(paused, "seek", {"time": 13.125}) == ({"success": True}, None)
    _, resumed = _apply(paused, "toggle_play", {"isPlaying": True}, timestamp=5000)
    assert resumed["position_ms"] == 13_125 and resumed["anchor_at_ms"] == 5000

    ended = {"queueId": str(started["current_queue_id"])}
    _, advanced = _apply(resumed, "finish_song", ended, timestamp=7500)
    assert advanced["current_track"]["id"] == "2"
    assert (advanced["position_ms"], advanced["anchor_at_ms"]) == (0, 7500)
    assert _apply(advanced, "finish_song", ended) == ({"success": True}, None)
    _, empty = _apply(
        advanced, "finish_song", {"queueId": str(advanced["current_queue_id"])}
    )
    assert empty["current_track"] is None and empty["current_queue_id"] is None
    assert not empty["playing"] and empty["position_ms"] == 0 and empty["queue"] == []
    assert _apply(empty, "finish_song", ended) == ({"success": True}, None)


def test_duration_report_and_timed_advance_are_bound_to_current_queue_item(room):
    _, started = _apply(room, "add_songs", {"songs": [_song(1), _song(2)]})
    ended = {"queueId": str(started["current_queue_id"])}
    report = {**ended, "durationMs": 12_500}
    with pytest.raises(RoomError, match="仅房主"):
        _apply(started, "report_track_duration", report, _MEMBER)
    _, updated = _apply(started, "report_track_duration", report)
    assert updated["current_duration_ms"] == 12_500
    assert updated["position_ms"] == started["position_ms"]
    assert updated["anchor_at_ms"] == started["anchor_at_ms"]
    assert (
        _apply(updated, "report_track_duration", {**report, "durationMs": 12_549})[1]
        is None
    )
    assert advance_due(updated, 99_000) is None

    scheduled = {**updated, "playback_ends_at_ms": 15_500}
    assert advance_due(scheduled, 15_499) is None
    advanced = advance_due(scheduled, 15_500)
    assert advanced["current_track"]["id"] == "2"
    assert advanced["current_duration_ms"] is None
    assert advanced["position_ms"] == 0 and advanced["anchor_at_ms"] == 15_500
    assert _apply(advanced, "report_track_duration", report)[1] is None
    assert _apply(advanced, "finish_song", ended)[1] is None
    assert _apply(advanced, "skip_song", ended)[1] is None


def test_write_playback_persists_duration_and_version_together(room):
    room["id"] = "ROOM01"
    _, started = _apply(room, "add_song", {"song": _song(1)})
    queue_id = started["current_queue_id"]
    _, reported = _apply(
        started,
        "report_track_duration",
        {"queueId": str(queue_id), "durationMs": 12_500},
    )

    class Cursor:
        def execute(self, statement, params):
            assert statement.count("%s") == len(params)
            assert params[1:] == (queue_id, 0, 2000, True, 3, 12_500, "ROOM01")

    _write_playback(Cursor(), started, reported)


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("add_song", {"song": _song(9), "jump": True}),
        ("toggle_play", {"isPlaying": True}),
        ("seek", {"time": 2}),
        ("skip_song", {}),
        ("finish_song", {"queueId": str(uuid4())}),
        ("clear_queue", {}),
    ],
)
def test_owner_only_controls_use_actor_account(room, event, payload):
    with pytest.raises(RoomError, match="仅房主") as error:
        _apply(room, event, {**payload, "ownerId": _MEMBER.room_user_id}, _MEMBER)
    assert error.value.status == 403
    assert room["version"] == 1


def test_member_removal_ownership_and_owner_cleanup(room):
    _, started = _apply(room, "add_songs", {"songs": [_song(1), _song(2)]})
    _, queued = _apply(started, "add_song", {"song": _song(3)}, _MEMBER)
    owner_item, member_item = queued["queue"]
    with pytest.raises(RoomError, match="只能删除自己点的歌"):
        _apply(
            queued,
            "remove_song",
            {"queueId": owner_item["queueId"], "requestedById": _MEMBER.room_user_id},
            _MEMBER,
        )
    _, removed = _apply(
        queued, "remove_song", {"queueId": member_item["queueId"]}, _MEMBER
    )
    assert removed["queue"] == [owner_item]
    _, cleared = _apply(removed, "clear_queue", {})
    assert cleared["queue"] == []
    assert cleared["version"] == queued["version"] + 2
    assert cleared["current_queue_id"] == queued["current_queue_id"]
    assert _apply(cleared, "clear_queue", {}) == ({"success": True}, None)


def test_queue_limit_counts_waiting_items_and_duplicate_retry_is_noop(room):
    _, current = _apply(room, "add_song", {"song": _song(0)})
    for start in (1, 101):
        payload = {"songs": [_song(i) for i in range(start, start + 100)]}
        ack, current = _apply(current, "add_songs", payload)
        assert ack["added"] == 100
    ack, updated = _apply(current, "add_songs", payload)
    assert ack == {"success": True, "added": 0, "skipped": 100, "failed": 0}
    assert updated is None

    with pytest.raises(RoomError, match="200") as error:
        _apply(current, "add_songs", {"songs": [_song(200), _song(201)]})
    assert error.value.code == "QUEUE_FULL"
    assert current["version"] == 4 and len(current["queue"]) == 200


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("seek", {"time": float("nan")}),
        ("seek", {"time": float("inf")}),
        ("seek", {"time": -1}),
        ("seek", {"time": True}),
        ("seek", {"time": 86401}),
        ("toggle_play", {"isPlaying": "false"}),
        ("finish_song", {}),
        ("report_track_duration", {"queueId": "a", "durationMs": True}),
        ("report_track_duration", {"queueId": "a", "durationMs": 999}),
        ("add_songs", {"songs": [_song(1)] * 101}),
        ("add_song", {"song": {"id": 1, "name": "Invalid identifier"}}),
    ],
)
def test_invalid_payload(event, payload):
    with pytest.raises(RoomError) as error:
        parse_command(event, payload)
    assert error.value.code == "INVALID_PAYLOAD"


def test_read_only_owner_is_rejected_before_accessing_storage():
    repository = RoomRepository(None)
    with pytest.raises(RoomError) as error:
        repository.mutate_playback("ABC123", _OWNER, True, "clear_queue", {})
    assert error.value.code == "ROOM_READ_ONLY"
