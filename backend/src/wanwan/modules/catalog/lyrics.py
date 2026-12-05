import json
import re
from collections.abc import Mapping
from typing import Literal, TypedDict

_WORD_FORMATS = frozenset({"yrc", "qrc", "krc", "ttml", "enhanced-lrc"})
_MAX_FIELD_UNITS = 1024 * 1024
_TIMESTAMP = re.compile(r"\[[0-9]{1,3}:[0-9]{2}(?:[.:][0-9]{1,3})?\]")


class StructuredLyrics(TypedDict):
    version: int
    lyric: str
    translation: str
    romanization: str
    wordLyric: str
    wordFormat: str
    source: Literal["amll", "platform", "lrc"]


def normalize_structured_lyrics(body: str) -> StructuredLyrics:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        data = body
    if isinstance(data, str):
        data = {"lyric": data}
    if not isinstance(data, Mapping):
        data = {}
    nested = data.get("data")
    if isinstance(nested, (Mapping, list)):
        data = nested if isinstance(nested, Mapping) else {}

    word_lyric = _text(data.get("wordLyric"))
    word_format = data.get("wordFormat")
    if (
        not word_lyric
        or not isinstance(word_format, str)
        or word_format not in _WORD_FORMATS
    ):
        word_lyric, word_format = "", ""
    return {
        "version": 1,
        "lyric": _lyric(_first_main_value(data, "lyric", "lrc")),
        "translation": _first_lyric(data, "translation", "tlyric", "ytlyric", "ytlrc"),
        "romanization": _lyric(_first_main_value(data, "romanization", "romalrc")),
        "wordLyric": word_lyric,
        "wordFormat": word_format,
        "source": ("amll" if data.get("source") == "amll" else "platform")
        if word_format
        else "lrc",
    }


def normalize_plain_lyrics(body: str) -> str:
    text = body.strip().removeprefix("@").strip()
    if text.startswith(("{", '"')):
        lyrics = normalize_structured_lyrics(text)
        original = lyrics["lyric"]
        if _TIMESTAMP.search(original):
            translation = lyrics["translation"]
            return f"{original}\n{translation}" if translation else original
    return text


def _first_main_value(data: Mapping, primary: str, alias: str) -> object:
    value = data.get(primary)
    # JavaScript keeps an empty object or array ahead of the alias.
    return value if value or isinstance(value, (Mapping, list)) else data.get(alias)


def _first_lyric(data: Mapping, *keys: str) -> str:
    return next((value for key in keys if (value := _lyric(data.get(key)))), "")


def _lyric(value: object) -> str:
    return _text(value.get("lyric")) if isinstance(value, Mapping) else _text(value)


def _text(value: object) -> str:
    if not isinstance(value, str) or len(value) > _MAX_FIELD_UNITS:
        return ""
    units = len(value.encode("utf-16-le", errors="surrogatepass")) // 2
    return value if units <= _MAX_FIELD_UNITS else ""
