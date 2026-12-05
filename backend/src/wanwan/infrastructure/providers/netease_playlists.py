import asyncio
import json
import re
from urllib.parse import parse_qs, urlsplit

import httpx2

from wanwan.infrastructure.providers.meting_catalog import safe_netease_cover

PLAYLIST_ID = re.compile(r"[0-9]{4,32}")
_SHARE_URL = re.compile(r"https?://[^\s<>「」“”\u3400-\u9fff]+", re.IGNORECASE)
_HOSTS = {"music.163.com", "y.music.163.com"}
_DETAIL_URL = "https://music.163.com/api/playlist/detail"
_MAX_DETAIL_BYTES = 4 * 1024 * 1024


class NeteasePlaylistUnavailable(RuntimeError):
    pass


def parse_playlist_id(value: str) -> str | None:
    value = value.strip()
    if PLAYLIST_ID.fullmatch(value):
        return value
    match = _SHARE_URL.search(value)
    if not match:
        return None
    try:
        url = urlsplit(match[0].rstrip(".,;，。；)）]"))
        if (
            url.hostname not in _HOSTS
            or url.netloc.lower() != url.hostname
            or url.username is not None
        ):
            return None
        if url.path in {"", "/"} and url.fragment.startswith("/"):
            url = urlsplit(url.fragment)
    except ValueError:
        return None
    if match_id := re.fullmatch(r"/(?:m/)?playlist/([0-9]{4,32})/?", url.path):
        return (
            match_id[1]
            if "id" not in parse_qs(url.query, keep_blank_values=True)
            else None
        )
    if url.path.rstrip("/") not in {"/playlist", "/m/playlist"}:
        return None
    ids = parse_qs(url.query, keep_blank_values=True).get("id", [])
    return ids[0] if len(ids) == 1 and PLAYLIST_ID.fullmatch(ids[0]) else None


def playlist_search_items(body: bytes) -> list[dict]:
    try:
        rows = json.loads(body)
    except (ValueError, RecursionError):
        raise NeteasePlaylistUnavailable("Invalid playlist search response") from None
    if not isinstance(rows, list):
        raise NeteasePlaylistUnavailable("Invalid playlist search response")
    items = []
    for row in rows:
        if isinstance(row, dict) and (item := _metadata(row)):
            items.append(item)
    return items


def _metadata(raw: dict) -> dict | None:
    identifier = raw.get("id")
    if type(identifier) is int and 0 < identifier < 10**32:
        identifier = str(identifier)
    if not isinstance(identifier, str) or not PLAYLIST_ID.fullmatch(identifier):
        return None
    creator = raw.get("creator") or raw.get("user") or raw.get("creatorName")
    if isinstance(creator, dict):
        creator = creator.get("nickname") or creator.get("name")
    return {
        "id": identifier,
        "name": _text(raw.get("name") or raw.get("title"), 180) or "未命名歌单",
        "coverImgUrl": safe_netease_cover(
            _text(
                raw.get("coverImgUrl")
                or raw.get("cover")
                or raw.get("pic")
                or raw.get("picUrl"),
                2048,
            )
        ),
        "creator": _text(creator, 120),
        "creatorName": _text(creator, 120),
        "trackCount": _count(
            raw.get("trackCount") or raw.get("track_count") or raw.get("song_count")
        ),
        "playCount": _count(
            raw.get("playCount") or raw.get("playcount") or raw.get("play_count")
        ),
    }


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str) or re.search(r"[\ud800-\udfff]", value):
        return ""
    return value.strip()[:limit]


def _count(value: object) -> int:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
        value = int(value)
    return min(2**53 - 1, max(0, value)) if type(value) is int else 0


class NeteasePlaylistDetails:
    def __init__(self, client: httpx2.AsyncClient) -> None:
        self._client = client
        self._slots = asyncio.Semaphore(3)

    async def read_many(self, ids: tuple[str, ...]) -> list[dict]:
        results = await asyncio.gather(*(self.read(item) for item in ids))
        return [result for result in results if result is not None]

    async def read(self, identifier: str) -> dict | None:
        if not PLAYLIST_ID.fullmatch(identifier):
            return None
        try:
            async with asyncio.timeout(6), self._slots:
                request = httpx2.Request(
                    "GET",
                    _DETAIL_URL,
                    params={"id": identifier},
                    headers={
                        "User-Agent": "Mozilla/5.0",
                        "Accept-Encoding": "identity",
                    },
                )
                upstream = await self._client.send(
                    request, auth=None, stream=True, follow_redirects=False
                )
                try:
                    if (
                        upstream.status_code != 200
                        or upstream.headers.get("Content-Encoding", "identity").lower()
                        != "identity"
                    ):
                        return None
                    body = bytearray()
                    async for chunk in upstream.aiter_raw():
                        if len(body) + len(chunk) > _MAX_DETAIL_BYTES:
                            return None
                        body.extend(chunk)
                    data = json.loads(body)
                finally:
                    await upstream.aclose()
        except (TimeoutError, httpx2.HTTPError, ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or data.get("code") != 200:
            return None
        result = data.get("result")
        meta = _metadata(result) if isinstance(result, dict) else None
        return meta if meta and meta["id"] == identifier else None
