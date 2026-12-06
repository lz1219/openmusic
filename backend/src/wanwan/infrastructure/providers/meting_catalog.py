import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hmac import digest
from urllib.parse import urlsplit

import httpx2

from wanwan.infrastructure.providers.meting_signing import meting_authorization

_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_COVER_HOST = re.compile(r"p[0-9]{1,3}\.music\.126\.net", re.ASCII)
_COVER_PATH = re.compile(
    r"(?:/[A-Za-z0-9_+=-]+)*/[A-Za-z0-9_+=-]+\.(?:jpe?g|png|gif|webp)",
    re.IGNORECASE | re.ASCII,
)
_COVER_QUERY = {
    "param": re.compile(r"[0-9]{1,4}y[0-9]{1,4}"),
    "v": re.compile(r"[0-9]{1,20}"),
}
_PICTURE_SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}


class MetingCatalogUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class CatalogPicture:
    data: bytes | None = None
    media_type: str | None = None
    redirect_url: str | None = None


@dataclass(frozen=True)
class MetingCatalogSettings:
    base_url: str
    token: str = field(repr=False)

    def configuration_proof(self, gateway_secret: str) -> str:
        return digest(
            gateway_secret.encode(), f"{self.base_url}\n{self.token}".encode(), "sha256"
        ).hex()


class PublicMetingCatalog:
    def __init__(
        self, settings: MetingCatalogSettings, client: httpx2.AsyncClient
    ) -> None:
        self._settings = settings
        self._client = client

    async def search(self, parameters: dict[str, str], account_id: str = "") -> bytes:
        body = await self._read("search", parameters, account_id)
        try:
            rows = json.loads(body.decode("utf-8"), parse_constant=_invalid_constant)
        except (ValueError, RecursionError) as error:
            raise MetingCatalogUnavailable("Meting returned invalid JSON") from error
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise MetingCatalogUnavailable("Meting search did not return a song array")
        return body

    async def lyrics(self, parameters: dict[str, str], account_id: str = "") -> str:
        body = await self._read("lrc", parameters, account_id)
        return body.decode("utf-8", errors="replace")

    async def song(self, parameters: dict[str, str], account_id: str = "") -> bytes:
        _validate_browser_parameters(parameters)
        return await self._read("song", parameters, account_id)

    async def search_playlists(self, keyword: str, account_id: str) -> bytes:
        return await self._read("search_playlist", {"id": keyword}, account_id)

    async def playlist(self, playlist_id: str, account_id: str) -> bytes:
        _validate_browser_parameters({"id": playlist_id})
        return await self._read("playlist", {"id": playlist_id}, account_id)

    async def picture(self, parameters: dict[str, str]) -> CatalogPicture:
        _validate_browser_parameters(parameters, picture=True)
        async with self._response("pic", parameters, "") as response:
            if response.status_code in _REDIRECT_STATUSES:
                return self._picture_redirect(response.headers.get("location", ""))
            response.raise_for_status()
            if response.status_code != 200:
                raise MetingCatalogUnavailable(
                    "Meting picture returned an unexpected status"
                )
            media_type = (
                response.headers.get("content-type", "")
                .partition(";")[0]
                .strip()
                .lower()
            )
            if media_type != "text/plain" and media_type not in _PICTURE_SIGNATURES:
                raise MetingCatalogUnavailable(
                    "Meting picture returned an unsupported type"
                )
            if (
                response.headers.get("content-encoding", "identity").lower()
                != "identity"
            ):
                raise MetingCatalogUnavailable(
                    "Meting picture returned an unsupported encoding"
                )
            if media_type == "text/plain":
                data = await _read_body(response, limit=1024)
                return self._picture_redirect(
                    data.decode("ascii", errors="replace")
                    .strip()
                    .removeprefix("@")
                    .strip()
                )
            data = await _read_body(response)
            if not data.startswith(_PICTURE_SIGNATURES[media_type]) or (
                media_type == "image/webp" and data[8:12] != b"WEBP"
            ):
                raise MetingCatalogUnavailable(
                    "Meting picture does not match its media type"
                )
            return CatalogPicture(data=data, media_type=media_type)

    def _picture_redirect(self, location: str) -> CatalogPicture:
        url = safe_netease_cover(location)
        if (
            not url
            or urlsplit(url).hostname == httpx2.URL(self._settings.base_url).host
        ):
            raise MetingCatalogUnavailable("Meting picture returned an unsafe URL")
        return CatalogPicture(redirect_url=url)

    async def source_song(
        self, source: str, parameters: dict[str, str], account_id: str = ""
    ) -> bytes:
        if source not in {"kugou"}:
            raise ValueError("Unsupported Meting source")
        if parameters.keys() != {"id"} or not re.fullmatch(
            r"[A-Za-z0-9]{1,64}", parameters.get("id", "")
        ):
            raise ValueError("Invalid source song parameters")
        return await self._read("song", {"server": source, **parameters}, account_id)

    async def source_playback(
        self, source: str, song_id: str, account_id: str = ""
    ) -> tuple[str, str]:
        if source not in {"kugou"} or not re.fullmatch(r"[A-Za-z0-9]{1,64}", song_id):
            raise ValueError("Invalid source playback parameters")
        body = await self._read("url", {"server": source, "id": song_id}, account_id)
        return body.decode("utf-8", errors="replace"), httpx2.URL(
            self._settings.base_url
        ).host

    async def source_lyrics(
        self, source: str, song_id: str, account_id: str = ""
    ) -> str:
        if source not in {"kugou"} or not re.fullmatch(r"[A-Za-z0-9]{1,64}", song_id):
            raise ValueError("Invalid source lyric parameters")
        body = await self._read("lrc", {"server": source, "id": song_id}, account_id)
        return body.decode("utf-8", errors="replace")

    async def playback(
        self, parameters: dict[str, str], account_id: str = ""
    ) -> tuple[str, str]:
        body = await self._read("url", parameters, account_id)
        return body.decode("utf-8", errors="replace"), httpx2.URL(
            self._settings.base_url
        ).host

    async def _read(
        self, operation: str, parameters: dict[str, str], account_id: str
    ) -> bytes:
        async with self._response(operation, parameters, account_id) as response:
            if operation == "url" and response.status_code in _REDIRECT_STATUSES:
                return response.headers.get("location", "").encode()
            if operation == "url" and response.status_code == 403:
                body = await _read_body(response, limit=1024)
                if is_missing_playback(body.decode("utf-8", errors="replace")):
                    return body
            response.raise_for_status()
            return await _read_body(response)

    @asynccontextmanager
    async def _response(
        self, operation: str, parameters: dict[str, str], account_id: str
    ) -> AsyncIterator[httpx2.Response]:
        request = httpx2.Request(
            "GET",
            f"{self._settings.base_url}/api",
            params={"server": "netease", "type": operation, **parameters},
        )
        request.headers.update(
            meting_authorization(request, self._settings.token, account_id)
        )
        if operation == "pic":
            request.headers["Accept-Encoding"] = "identity"
        try:
            async with asyncio.timeout(8):
                response = await self._client.send(
                    request, stream=True, follow_redirects=False
                )
                try:
                    yield response
                finally:
                    await response.aclose()
        except (httpx2.HTTPError, TimeoutError) as error:
            raise MetingCatalogUnavailable("Meting catalog is unavailable") from error


async def _read_body(
    response: httpx2.Response, *, limit: int = _MAX_RESPONSE_BYTES
) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=65536):
        if len(body) + len(chunk) > limit:
            raise MetingCatalogUnavailable("Meting response exceeds the size limit")
        body.extend(chunk)
    return bytes(body)


def _validate_browser_parameters(
    parameters: dict[str, str], *, picture: bool = False
) -> None:
    allowed = {"id", "size"} if picture else {"id"}
    size = parameters.get("size")
    if (
        parameters.keys() - allowed
        or not re.fullmatch(r"[0-9]{1,32}", parameters.get("id", ""))
        or (
            size is not None
            and (not re.fullmatch(r"[0-9]{1,4}", size) or not 1 <= int(size) <= 2048)
        )
    ):
        raise ValueError(
            "Invalid NetEase picture parameters"
            if picture
            else "Invalid NetEase song parameters"
        )


def safe_netease_cover(value: str) -> str:
    if (
        len(value) > 1000
        or "#" in value
        or any(not 0x21 <= ord(char) <= 0x7E for char in value)
    ):
        return ""
    try:
        url = urlsplit(value)
        host = url.hostname or ""
    except ValueError:
        return ""
    if (
        url.scheme != "https"
        or not _COVER_HOST.fullmatch(host)
        or url.netloc.lower() not in {host, f"{host}:443"}
        or not _COVER_PATH.fullmatch(url.path)
    ):
        return ""
    seen = set()
    for pair in url.query.split("&") if url.query else ():
        key, _, val = pair.partition("=")
        if (
            key in seen
            or key not in _COVER_QUERY
            or not _COVER_QUERY[key].fullmatch(val)
        ):
            return ""
        seen.add(key)
    return value


def _invalid_constant(_value: str) -> None:
    raise ValueError("Invalid JSON constant")


def is_missing_playback(body: str) -> bool:
    try:
        fields = json.loads(body, object_pairs_hook=list)
    except (ValueError, RecursionError):
        return False
    return fields == [("error", "no url")]
