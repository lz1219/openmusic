import pytest

from wanwan.modules.rooms.models import JoinRoom, RoomActor, RoomError
from wanwan.modules.rooms.service import RoomService


def test_invite_lock_and_unlock_use_server_owner_and_do_not_return_the_password():
    owner = RoomActor("owner", "owner-user", "房主")
    guest = RoomActor("guest", "guest-user", "访客")
    room = {
        "id": "ABC123",
        "name": "共听",
        "owner_account_id": owner.account_id,
        "owner_room_user_id": owner.room_user_id,
        "owner_nickname": owner.nickname,
        "is_locked": False,
        "password_digest": None,
        "playing": False,
        "anchor_at_ms": 1,
        "created_at_ms": 1,
        "position_ms": 0,
        "current_track": None,
        "current_queue_id": None,
        "version": 1,
    }

    class Repository:
        def read(self, room_id):
            assert room_id == room["id"]
            return room

        def read_access(self, room_id):
            self.read(room_id)
            return {
                "name": room["name"],
                "owner_account_id": room["owner_account_id"],
                "is_locked": room["is_locked"],
                "has_password": room["password_digest"] is not None,
            }

        def set_lock(self, room_id, account_id, locked, digest):
            assert account_id == owner.account_id
            room.update(is_locked=locked, password_digest=digest)
            return self.read_access(room_id)

    service = RoomService(Repository(), lambda *_: 0)

    def join(member, password=None):
        return service.join(
            member,
            JoinRoom.model_validate({"roomId": room["id"], "password": password}),
            "sid",
        )

    with pytest.raises(RoomError) as denied:
        service.set_lock(room["id"], guest, {"locked": True})
    assert denied.value.code == "ROOM_FORBIDDEN"
    with pytest.raises(RoomError) as malformed:
        service.set_lock(room["id"], owner, {"locked": True, "password": "x"})
    assert malformed.value.code == "ROOM_INPUT_INVALID"

    assert service.set_lock(room["id"], owner, {"locked": True}) == {
        "id": room["id"],
        "isLocked": True,
        "hasPassword": False,
    }
    assert join(owner)["room"]["isLocked"]
    with pytest.raises(RoomError) as closed:
        join(guest)
    assert closed.value.code == "ROOM_LOCKED"

    assert service.set_lock(
        room["id"], owner, {"locked": True, "password": "abcde"}
    ) == {
        "id": room["id"],
        "isLocked": True,
        "hasPassword": True,
    }
    with pytest.raises(RoomError) as password:
        join(guest, "wrong")
    assert password.value.code == "ROOM_PASSWORD_INCORRECT"
    assert join(guest, "abcde")["room"]["hasPassword"]
    service.set_lock(room["id"], owner, {"locked": False})
    assert service.check(room["id"]) == {
        "name": "共听",
        "isLocked": False,
        "hasPassword": False,
    }
    assert join(guest)["success"]
