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


class TrackKey(BaseModel):
    source: Literal["netease", "tencent", "kugou", "qishui"]
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class TrackMetadata(TrackKey):
    name: str = Field(min_length=1, max_length=100)
    artist: str = Field(default="未知歌手", max_length=100)
    album: str = Field(default="", max_length=100)
    pic: str = ""

    @field_validator("name", "artist", "album", mode="before")
    @classmethod
    def trim_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("pic")
    @classmethod
    def filter_cover(cls, value: str) -> str:
        value = value.strip()
        if (
            len(value) > 1000
            or "\\" in value
            or any(
                char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
            )
        ):
            return ""
        try:
            url = urlsplit(value)
            if (
                url.scheme != "https"
                or not url.netloc.isascii()
                or "%" in url.netloc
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
