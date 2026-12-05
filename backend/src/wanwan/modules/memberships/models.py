from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type Platform = Literal["netease", "tencent", "kugou", "qishui"]
PLATFORMS: tuple[Platform, ...] = ("netease", "tencent", "kugou", "qishui")


class MembershipError(RuntimeError):
    pass


class LegacyMetadata(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    platform: Platform
    cookie_id: str = Field(alias="cookieId", min_length=1, max_length=256)
    nickname: str = Field(default="", max_length=64)
    provider_name: str = Field(default="", alias="providerName", max_length=64)
    avatar_url: str = Field(default="", alias="avatarUrl", max_length=512)
    provider_user_id: str = Field(default="", alias="userId", max_length=64)
    has_vip: bool = Field(default=False, alias="hasVip")
    has_svip: bool = Field(default=False, alias="hasSvip")
    can_search_songs: bool = Field(default=True, alias="canSearchSongs")
    can_search_playlists: bool = Field(default=True, alias="canSearchPlaylists")
    is_valid: bool = Field(default=True, alias="isValid")
    shared: bool = False
    revoke_token: str = Field(
        default="", alias="revokeToken", max_length=128, repr=False
    )
    updated_at_ms: int = Field(alias="updatedAt", ge=0, le=2**53 - 1)


class LegacyRecord(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    metadata: LegacyMetadata
    cookie: str = Field(max_length=65536, repr=False)


class LegacyTombstone(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    deleted: Literal[True]
    updated_at_ms: int = Field(alias="updatedAt", ge=0, le=2**53 - 1)


@dataclass(frozen=True)
class Credential:
    cookie: str = field(repr=False)
    revoke_token: str = field(default="", repr=False)


@dataclass(frozen=True)
class LegacyMembership:
    platform: Platform
    updated_at_ms: int
    metadata: LegacyMetadata | None = None
    credential: Credential | None = field(default=None, repr=False)
