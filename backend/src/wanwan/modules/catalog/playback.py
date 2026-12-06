import json
import math
from urllib.parse import urlsplit

from wanwan.modules.catalog.media import normalize_kugou_stream_url

_NETEASE_MEDIA_DOMAINS = ("163.com", "126.net", "netease.com")


def normalize_netease_playback(body: str, upstream_host: str) -> dict | None:
    text = body.strip()
    data = {}
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            return None
        if (
            data.get("success") is False
            or data.get("error")
            or data.get("code")
            in (
                "MUSIC_ACCOUNT_INVALID",
                "MUSIC_ACCOUNT_UNAVAILABLE",
                "MUSIC_VERIFICATION_REQUIRED",
            )
        ):
            return None
    raw_url = data.get("url") if text.startswith("{") else text
    if not isinstance(raw_url, str):
        return None
    url = raw_url.strip().removeprefix("@").strip()
    if not _valid_media_url(url, upstream_host):
        return None

    quality = data.get("quality")
    playback = {
        "url": url,
        "quality": quality.strip() if isinstance(quality, str) else "",
    }
    duration = _number(data.get("duration"))
    if duration is not None and 0 < duration <= 2**53 - 1:
        playback["duration"] = math.floor(
            (duration * 1000 if duration < 10_000 else duration) + 0.5
        )
    loudness = data.get("loudness")
    if isinstance(loudness, dict):
        measures = {
            key: value
            for key in ("gain", "peak", "lra")
            if (value := _number(loudness.get(key))) is not None
        }
        if measures:
            playback["loudness"] = measures
    if data.get("trial") is True or _trial_interval(data.get("freeTrialInfo")):
        playback["trial"] = True
    return playback


def normalize_kugou_playback(body: str) -> dict | None:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("success") is False or data.get("error"):
        return None
    raw_url = data.get("url")
    if not isinstance(raw_url, str) or normalize_kugou_stream_url(raw_url) is None:
        return None
    playback = {"url": raw_url, "quality": ""}
    quality = data.get("quality")
    if isinstance(quality, str):
        playback["quality"] = quality.strip()
    duration = _number(data.get("duration"))
    if duration is not None and 0 < duration <= 2**53 - 1:
        playback["duration"] = math.floor(
            (duration * 1000 if duration < 10_000 else duration) + 0.5
        )
    loudness = data.get("loudness")
    if isinstance(loudness, dict):
        measures = {
            key: value
            for key in ("gain", "peak", "lra")
            if (value := _number(loudness.get(key))) is not None
        }
        if measures:
            playback["loudness"] = measures
    return playback


def _valid_media_url(url: str, upstream_host: str) -> bool:
    if (
        not url
        or len(url) > 8192
        or "\\" in url
        or any(char.isspace() or ord(char) < 32 for char in url)
    ):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = {"http": 80, "https": 443}.get(parsed.scheme)
        if (
            not port
            or parsed.port not in {None, port}
            or parsed.username is not None
            or parsed.password is not None
        ):
            return False
    except ValueError:
        return False
    if (
        host == upstream_host
        or host in {"music.163.com", "www.music.163.com"}
        and "/song/media/outer/url" in parsed.path.lower()
    ):
        return False
    return any(
        host == domain or host.endswith(f".{domain}")
        for domain in _NETEASE_MEDIA_DOMAINS
    )


def _trial_interval(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    start, end = _number(value.get("start")), _number(value.get("end"))
    return start is not None and end is not None and end > start


def _number(value: object) -> float | None:
    if type(value) not in {float, int, str}:
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None
