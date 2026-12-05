from dataclasses import dataclass
from time import time_ns
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from wanwan.modules.catalog.models import TrackMetadata

MAX_ROOM_POSITION_MS = 86_400_000


class RoomError(RuntimeError):
    def __init__(
        self, code: str, message: str, status: int = 400, *, retry_after: int = 0
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.retry_after = retry_after


class RoomTrack(TrackMetadata):
    source: Literal["netease", "tencent", "kugou", "qishui"] = "netease"
    model_config = ConfigDict(str_strip_whitespace=True)

    @field_validator("name", "artist", "album")
    @classmethod
    def validate_metadata(cls, value: str) -> str:
        return _validate_text(value)


class QuickPlayback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    song: RoomTrack | None
    position: float = Field(ge=0, le=86400, allow_inf_nan=False)
    playing: bool


class CreateRoom(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(default="一起听", max_length=50)
    password: str = Field(default="", max_length=64, repr=False)
    quick_playback: QuickPlayback | None = Field(default=None, alias="quickPlayback")

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return _validate_text(value or "一起听")

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return _validate_text(value)

    @model_validator(mode="after")
    def require_invite_password(self) -> "CreateRoom":
        if (self.password and len(self.password) < 4) or (
            self.quick_playback is not None and not self.password
        ):
            raise ValueError("房间密码至少 4 位")
        return self


class JoinRoom(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)

    room_id: str = Field(alias="roomId", pattern=r"^[A-Z0-9]{6}$")
    password: str | None = Field(default=None, max_length=64, repr=False)
    read_only: bool = Field(default=False, alias="readOnly")

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str | None) -> str | None:
        return _validate_text(value) if value is not None else None


class SetRoomLock(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    locked: bool
    password: str | None = Field(default=None, max_length=64, repr=False)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str | None) -> str | None:
        return _validate_text(value) if value is not None else None

    @model_validator(mode="after")
    def require_complete_password(self) -> "SetRoomLock":
        if self.locked and self.password and len(self.password) < 4:
            raise ValueError("房间密码至少 4 位")
        return self


@dataclass(frozen=True)
class RoomActor:
    account_id: str
    room_user_id: str
    nickname: str


def now_ms() -> int:
    return time_ns() // 1_000_000


def _validate_text(value: str) -> str:
    value.encode("utf-8")
    if "\x00" in value:
        raise ValueError("文字包含无效字符")
    return value
