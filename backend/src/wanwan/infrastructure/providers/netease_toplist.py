import json
import math
import re
from typing import Literal, NotRequired, TypedDict
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2

TOPLIST_ID = "3778678"
TOPLIST_LIMIT = 200
TOPLIST_URL = f"https://music.163.com/discover/toplist?id={TOPLIST_ID}"
_MAX_PAGE_BYTES = 4 * 1024 * 1024
_HEADERS = {
    "Accept": "text/html,application/xhtml+xml",
    "Referer": "https://music.163.com/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}
_TITLE = re.compile(r'<h2 class="f-ff2">([^<]+)</h2>', re.IGNORECASE)
_TITLE_BRAND = re.compile(r"网易云?音乐?|QQ\s*音乐?|酷狗音乐?", re.IGNORECASE)
_PREDATA = re.compile(
    r'id="song-list-pre-data"[^>]*>(.*?)</textarea>', re.IGNORECASE | re.DOTALL
)
_HIDDEN_LIST = re.compile(
    r'id="song-list-pre-cache".*?<ul class="f-hide">(.*?)</ul>',
    re.IGNORECASE | re.DOTALL,
)
_HIDDEN_SONG = re.compile(r'<a href="/song\?id=(\d+)">([^<]*)</a>', re.IGNORECASE)
_COVER_SIZE = re.compile(r"\d+y\d+", re.IGNORECASE)


class ToplistSong(TypedDict):
    id: str
    source: Literal["netease"]
    name: str
    artist: str
    album: NotRequired[str]
    pic: NotRequired[str]
    duration: NotRequired[int | float]


class Toplist(TypedDict):
    id: str
    name: str
    songs: list[ToplistSong]


class ToplistUpstreamError(RuntimeError):
    pass


def load_toplist(client: httpx2.Client) -> Toplist:
    try:
        with client.stream(
            "GET", TOPLIST_URL, headers=_HEADERS, timeout=8, follow_redirects=False
        ) as response:
            response.raise_for_status()
            page = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                page.extend(chunk)
                if len(page) > _MAX_PAGE_BYTES:
                    raise ToplistUpstreamError("Netease toplist page is too large")
        return parse_toplist(page.decode("utf-8"))
    except (httpx2.HTTPError, UnicodeDecodeError) as error:
        raise ToplistUpstreamError("Unable to load the Netease toplist") from error


def parse_toplist(page: str) -> Toplist:
    title = _TITLE.search(page)
    name = " ".join(_TITLE_BRAND.sub("", title[1]).split()) if title else ""
    songs = _parse_predata(page)
    if not songs and (hidden := _HIDDEN_LIST.search(page)):
        songs = [
            {
                "id": match[1],
                "source": "netease",
                "name": match[2].strip() or "未知歌曲",
                "artist": "未知歌手",
            }
            for match in _HIDDEN_SONG.finditer(hidden[1])
        ]
    if not songs:
        raise ToplistUpstreamError("Netease toplist contains no songs")
    return {"id": TOPLIST_ID, "name": name or "热榜", "songs": songs[:TOPLIST_LIMIT]}


def _parse_predata(page: str) -> list[ToplistSong]:
    match = _PREDATA.search(page)
    if not match:
        return []
    try:
        entries = json.loads(match[1])
    except (ValueError, RecursionError):
        return []
    if not isinstance(entries, list):
        return []
    return [song for entry in entries if (song := _normalize_song(entry)) is not None]


def _normalize_song(entry: object) -> ToplistSong | None:
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), (str, int)):
        return None
    track_id = str(entry["id"])
    if not re.fullmatch(r"[0-9]{1,32}", track_id):
        return None
    artists = entry.get("artists")
    names = (
        [
            artist["name"]
            for artist in artists
            if isinstance(artist, dict) and _text(artist.get("name"))
        ]
        if isinstance(artists, list)
        else []
    )
    song: ToplistSong = {
        "id": track_id,
        "source": "netease",
        "name": _text(entry.get("name")) or "未知歌曲",
        "artist": " / ".join(names) or "未知歌手",
    }
    album = entry.get("album")
    if isinstance(album, dict):
        if album_name := _text(album.get("name")):
            song["album"] = album_name
        if cover := _cover_url(album.get("picUrl")):
            song["pic"] = cover
    duration = entry.get("duration")
    if (
        type(duration) in (float, int)
        and 0 <= duration <= 2**53
        and math.isfinite(duration)
    ):
        song["duration"] = duration
    return song


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _cover_url(value: object) -> str:
    raw = _text(value).strip()
    if not raw:
        return ""
    try:
        url = urlsplit(raw)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username
            or url.password
        ):
            return ""
        query = parse_qsl(url.query, keep_blank_values=True)
    except ValueError:
        return ""
    if any(key == "param" and _COVER_SIZE.fullmatch(val) for key, val in query):
        params = [(key, val) for key, val in query if key != "param"]
        return urlunsplit(url._replace(query=urlencode(params)))
    return raw
