from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

_COVER_DOMAINS = frozenset(
    {
        "163.com",
        "126.net",
        "netease.com",
        "qq.com",
        "gtimg.com",
        "gtimg.cn",
        "tencentmusic.com",
        "kugou.com",
        "kugou.net",
        "kgimg.com",
        "kgcdn.com",
        "kgimg.net",
        "douyinpic.com",
    }
)


class LibraryError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class FavoriteKey(BaseModel):
    source: Literal["netease", "tencent", "kugou", "qishui"]
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class FavoriteTrack(FavoriteKey):
    name: str = Field(min_length=1, max_length=100)
    artist: str = Field(default="未知歌手", max_length=100)
    album: str = Field(default="", max_length=100)
    pic: str = ""
    duration: int | None = Field(default=None, ge=0, le=86400000)

    @field_validator("name", "artist", "album", mode="before")
    @classmethod
    def trim_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("pic")
    @classmethod
    def filter_cover(cls, value: str) -> str:
        value = value.strip()
        if len(value) > 1000 or any(char.isspace() for char in value):
            return ""
        try:
            url = urlsplit(value)
            if (
                url.scheme != "https"
                or url.username is not None
                or url.password is not None
                or url.port not in {None, 443}
            ):
                return ""
        except ValueError:
            return ""
        host = url.hostname or ""
        return (
            value
            if any(
                host == domain or host.endswith("." + domain)
                for domain in _COVER_DOMAINS
            )
            else ""
        )


class LegacyFavoriteTrack(FavoriteTrack):
    favorited_at_ms: int = Field(default=0, alias="favoritedAt", ge=0, le=(2**53) - 1)
    category: str = Field(default="", max_length=128)


class LegacyFavorites(BaseModel):
    account_id: str = Field(alias="accountId", pattern=r"^acct_[A-Za-z0-9_-]{16,64}$")
    room_user_id: str = Field(alias="roomUserId", pattern=r"^[A-Za-z0-9_-]{8,64}$")
    categories: list[str] = Field(max_length=50)
    favorites: list[LegacyFavoriteTrack] = Field(max_length=5000)


def category_name(value: str, *, allow_empty: bool = False) -> str:
    name = value.strip()
    if allow_empty and not name:
        return ""
    if not name or len(name) > 30 or name in {"未分类", "全部收藏"}:
        raise LibraryError(
            "INVALID_FAVORITE_CATEGORY",
            "分类名称无效，需为 1–30 个字符且不能使用系统分类名称",
        )
    return name
