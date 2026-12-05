from pydantic import BaseModel, Field

from wanwan.modules.catalog.models import TrackKey, TrackMetadata

FavoriteKey = TrackKey


class LibraryError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class FavoriteTrack(TrackMetadata):
    duration: int | None = Field(default=None, ge=0, le=86400000)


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
