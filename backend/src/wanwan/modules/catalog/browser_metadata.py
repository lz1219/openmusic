import json
import math
import re
from urllib.parse import parse_qs, urlsplit

from wanwan.infrastructure.providers.meting_catalog import (
    MetingCatalogUnavailable,
    safe_netease_cover,
)

_TRACK_ID = re.compile(r"[0-9]{1,32}")
_MAX_SAFE_INTEGER = 2**53 - 1


def catalog_songs(body: bytes, *, single: bool = False) -> list[dict]:
    """Project Meting JSON onto the browser's NetEase song fields."""
    rows = _song_rows(body, single=single)
    songs = []
    for row in rows[:1] if single else rows:
        if not isinstance(row, dict) or row.get("success") is False or row.get("error"):
            raise MetingCatalogUnavailable("Meting returned an invalid song row")
        if song := _normalize_song(row):
            songs.append(song)
    return songs


def imported_playlist_songs(body: bytes) -> tuple[list[dict], int]:
    rows = _song_rows(body)
    songs = []
    for row in rows:
        if not isinstance(row, dict) or row.get("success") is False or row.get("error"):
            continue
        if song := _normalize_song(row):
            songs.append({**song, "source": "netease"})
    return songs, len(rows)


def _song_rows(body: bytes, *, single: bool = False) -> list:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise MetingCatalogUnavailable("Meting returned invalid song JSON") from None
    if single and isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        raise MetingCatalogUnavailable("Meting did not return a song array")
    return payload


def _normalize_song(row: dict) -> dict | None:
    song_id = _song_id(row)
    if not song_id:
        return None
    song = {
        "id": song_id,
        "name": _text(row.get("name")) or _text(row.get("title")) or "未知歌曲",
        "artist": _artist(row),
        "album": _text(row.get("album")) or _text(row.get("album_name")),
        "pic": next(
            (
                url
                for key in ("pic", "cover", "album_pic")
                if (url := safe_netease_cover(_text(row.get(key))))
            ),
            "",
        ),
    }
    raw_duration = row.get("duration")
    if raw_duration is None:
        raw_duration = row.get("dt")
    if (duration := _duration(raw_duration)) is not None:
        song["duration"] = duration
    return song


def _song_id(row: dict) -> str:
    for key in ("id", "songId", "mid"):
        value = row.get(key)
        if type(value) is int and 0 <= value < 10**32:
            value = str(value)
        if isinstance(value, str) and _TRACK_ID.fullmatch(value.strip()):
            return value.strip()

    # Older Meting rows may only identify the track in their playback resolver.
    raw_url = row.get("url")
    if not isinstance(raw_url, str) or len(raw_url) > 2048:
        return ""
    if _TRACK_ID.fullmatch(raw_url):
        return raw_url
    try:
        resolver = urlsplit(raw_url)
    except ValueError:
        return ""
    if not resolver.path.endswith(("/api", "/api/meting")):
        return ""
    params = parse_qs(resolver.query, keep_blank_values=True)
    ids = params.get("id", [])
    if (
        params.get("type") == ["url"]
        and params.get("server") == ["netease"]
        and len(ids) == 1
        and _TRACK_ID.fullmatch(ids[0])
    ):
        return ids[0]
    return ""


def _artist(row: dict) -> str:
    for key in ("artist", "author", "artists", "ar"):
        value = row.get(key)
        if isinstance(value, list):
            names = (
                _text(item.get("name") if isinstance(item, dict) else item)
                for item in value
            )
            value = " / ".join(name for name in names if name)
        if text := _text(value):
            return text
    return "未知歌手"


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    # Lone surrogates from JSON escapes cannot be serialized by the browser endpoint.
    return "" if re.search(r"[\ud800-\udfff]", value) else value.strip()


def _duration(value: object) -> int | None:
    if type(value) not in {int, float, str}:
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if 0 < number <= _MAX_SAFE_INTEGER:
        whole = math.floor(number)
        return whole + int(number - whole >= 0.5) or None
    return None
