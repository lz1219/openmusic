import asyncio
import json
import re
from collections.abc import AsyncGenerator
from contextlib import aclosing
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import urlsplit, urlunsplit

import httpx2
from anyio import CancelScope
from redis import Redis
from redis.exceptions import RedisError
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

_CDN_HOST = re.compile(r"m[0-9]{0,62}\.music\.126\.net")
_KUGOU_CDN_HOST = re.compile(r"(?:[a-z0-9-]+\.)*kugou\.com")
_TICKET = re.compile(r"[A-Za-z0-9_-]{43}")
_NUMBER = r"[0-9]{1,19}"
_RANGE = re.compile(rf"bytes=({_NUMBER})?-({_NUMBER})?", re.IGNORECASE)
_CONTENT_RANGE = re.compile(
    rf"bytes ({_NUMBER})-({_NUMBER})/(\*|{_NUMBER})", re.IGNORECASE
)
_UNSATISFIED_RANGE = re.compile(rf"bytes \*/{_NUMBER}", re.IGNORECASE)
_CONTENT_LENGTH = re.compile(_NUMBER)
_AUDIO_TYPE = re.compile(r"audio/[a-z0-9!#$&^_.+-]+")
_MEDIA_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_MAX_MEDIA_BYTES = 64 * 1024 * 1024
_HEADER_TIMEOUT = 8
_STREAM_TIMEOUT = 120


class MediaTicketInvalid(RuntimeError):
    pass


class MediaUnavailable(RuntimeError):
    pass


def normalize_netease_stream_url(url: str) -> str | None:
    return _normalize_cdn_stream_url(url, _CDN_HOST, force_https=True)


def normalize_kugou_stream_url(url: str) -> str | None:
    return _normalize_cdn_stream_url(url, _KUGOU_CDN_HOST, force_https=False)


def normalize_stream_url(url: str) -> str | None:
    return normalize_netease_stream_url(url) or normalize_kugou_stream_url(url)


def _normalize_cdn_stream_url(
    url: str, host_pattern: re.Pattern[str], *, force_https: bool
) -> str | None:
    if (
        not url
        or len(url) > 8192
        or "\\" in url
        or "#" in url
        or any(not 0x21 <= ord(char) <= 0x7E for char in url)
    ):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    default_port = {"http": 80, "https": 443}.get(parsed.scheme)
    host = parsed.hostname or ""
    if (
        default_port is None
        or not host_pattern.fullmatch(host)
        or parsed.netloc.lower() not in {host, f"{host}:{default_port}"}
    ):
        return None
    scheme = "https" if force_https else parsed.scheme
    netloc = host if parsed.port in {None, default_port} else f"{host}:{parsed.port}"
    return urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))


def _ticket_key(ticket: str) -> str:
    return f"wanwan:catalog:media:{sha256(ticket.encode()).hexdigest()}"


class RedisMediaTickets:
    def __init__(self, client: Redis) -> None:
        self._client = client

    def issue(
        self, account_id: str, session_id: str, url: str, ttl_seconds: int = 1200
    ) -> str:
        if (
            not account_id
            or not session_id
            or type(ttl_seconds) is not int
            or ttl_seconds <= 0
        ):
            raise ValueError("Invalid media ticket scope or lifetime")
        url = normalize_stream_url(url)
        if url is None:
            raise MediaUnavailable("Invalid NetEase media URL")
        payload = json.dumps([account_id, session_id, url])
        try:
            for _ in range(3):
                ticket = token_urlsafe(32)
                if self._client.set(
                    _ticket_key(ticket), payload, ex=ttl_seconds, nx=True
                ):
                    return ticket
        except RedisError:
            raise MediaUnavailable("Media ticket storage unavailable") from None
        raise MediaUnavailable("Could not issue a media ticket")

    def resolve(self, ticket: str, account_id: str, session_id: str) -> str:
        """Resolve against the caller's already authenticated, current session."""
        if not account_id or not session_id or not _TICKET.fullmatch(ticket):
            raise MediaTicketInvalid("Invalid media ticket")
        try:
            payload = self._client.get(_ticket_key(ticket))
        except RedisError:
            raise MediaUnavailable("Media ticket storage unavailable") from None
        except UnicodeError:
            raise MediaTicketInvalid("Invalid media ticket") from None
        if payload is not None:
            try:
                record = json.loads(payload)
            except (ValueError, RecursionError):
                raise MediaTicketInvalid("Invalid media ticket") from None
            if (
                isinstance(record, list)
                and len(record) == 3
                and record[:2] == [account_id, session_id]
                and isinstance(record[2], str)
                and (url := normalize_stream_url(record[2])) is not None
            ):
                return url
        raise MediaTicketInvalid("Invalid media ticket")


async def stream_netease_media(
    client: httpx2.AsyncClient,
    url: str,
    range_header: str | None,
    *,
    head: bool = False,
) -> Response:
    """Use a dedicated client with TLS verification, trust_env=False and bounded limits."""
    target = normalize_stream_url(url)
    if target is None:
        raise MediaUnavailable("Invalid NetEase media URL")

    byte_range = None
    request_headers = {"Accept-Encoding": "identity"}
    if range_header is not None:
        match = (
            _RANGE.fullmatch(range_header.strip(" \t"))
            if len(range_header) <= 64
            else None
        )
        if match is None:
            return Response(status_code=416, headers=_MEDIA_HEADERS)
        first, last = (int(part) if part else None for part in match.groups())
        if (first is None and not last) or (
            first is not None and last is not None and last < first
        ):
            return Response(status_code=416, headers=_MEDIA_HEADERS)
        byte_range = first, last
        request_headers["Range"] = f"bytes={match[1] or ''}-{match[2] or ''}"

    request = httpx2.Request("HEAD" if head else "GET", target, headers=request_headers)
    upstream = None
    try:
        async with asyncio.timeout(_HEADER_TIMEOUT):
            upstream = await client.send(
                request, auth=None, stream=True, follow_redirects=False
            )
        headers, length = _response_headers(upstream, byte_range)
        if head or upstream.status_code == 416:
            response = Response(status_code=upstream.status_code, headers=headers)
            if head and upstream.status_code != 416 and length is None:
                del response.headers["content-length"]
            return response
        response = _MediaStream(upstream, headers, length)
        upstream = None  # The ASGI response now owns the connection.
        return response
    except (httpx2.HTTPError, httpx2.InvalidURL, TimeoutError):
        raise MediaUnavailable("NetEase media unavailable") from None
    finally:
        if upstream is not None:
            with CancelScope(shield=True):
                await upstream.aclose()


def _response_headers(
    upstream: httpx2.Response, byte_range: tuple[int | None, int | None] | None
) -> tuple[dict[str, str], int | None]:
    headers = dict(_MEDIA_HEADERS)
    content_range = upstream.headers.get("content-range")
    if upstream.headers.get("accept-ranges", "").lower() == "bytes":
        headers["Accept-Ranges"] = "bytes"
    if upstream.status_code == 416 and byte_range is not None:
        if content_range is not None:
            if not _UNSATISFIED_RANGE.fullmatch(content_range):
                raise MediaUnavailable("Invalid upstream Content-Range")
            headers["Content-Range"] = content_range
        return headers, None
    if upstream.status_code not in {200, 206}:
        raise MediaUnavailable("Unexpected NetEase media status")

    content_types = upstream.headers.get_list("content-type")
    if len(content_types) != 1:
        raise MediaUnavailable("Unexpected NetEase media type")
    mime = content_types[0].partition(";")[0].strip().lower()
    if not _AUDIO_TYPE.fullmatch(mime):
        raise MediaUnavailable("Unexpected NetEase media type")
    if upstream.headers.get("content-encoding", "identity").lower() != "identity":
        raise MediaUnavailable("Unexpected NetEase media encoding")
    headers["Content-Type"] = mime
    raw_length = upstream.headers.get("content-length")
    length = None
    if raw_length is not None:
        if not _CONTENT_LENGTH.fullmatch(raw_length):
            raise MediaUnavailable("Invalid upstream Content-Length")
        length = int(raw_length)
    if upstream.status_code == 206:
        match = _CONTENT_RANGE.fullmatch(content_range or "")
        if match is None or byte_range is None:
            raise MediaUnavailable("Missing or invalid upstream Content-Range")
        first, last = int(match[1]), int(match[2])
        total = None if match[3] == "*" else int(match[3])
        if not _matches_range(byte_range, first, last, total):
            raise MediaUnavailable("Unexpected upstream Content-Range")
        span = last - first + 1
        if length is not None and length != span:
            raise MediaUnavailable("Inconsistent upstream range length")
        length = span
        headers["Content-Range"] = content_range
    elif content_range is not None:
        raise MediaUnavailable("Unexpected upstream Content-Range")
    if length is not None:
        if length > _MAX_MEDIA_BYTES:
            raise MediaUnavailable("NetEase media exceeds the size limit")
        headers["Content-Length"] = str(length)
    return headers, length


def _matches_range(
    requested: tuple[int | None, int | None],
    first: int,
    last: int,
    total: int | None,
) -> bool:
    start, end = requested
    if last < first or (total is not None and last >= total):
        return False
    if start is None:
        return (
            end is not None
            and total is not None
            and first == max(0, total - end)
            and last == total - 1
        )
    return first == start and (end is None or last <= end)


class _MediaStream(StreamingResponse):
    def __init__(
        self, upstream: httpx2.Response, headers: dict[str, str], length: int | None
    ) -> None:
        self._upstream = upstream
        self._deadline = asyncio.get_running_loop().time() + _STREAM_TIMEOUT
        self._body = self._read(length)
        super().__init__(self._body, status_code=upstream.status_code, headers=headers)

    async def _read(self, length: int | None) -> AsyncGenerator[bytes]:
        remaining = _MAX_MEDIA_BYTES if length is None else length
        try:
            async with aclosing(self._upstream.aiter_raw()) as chunks:
                async for chunk in chunks:
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise MediaUnavailable("NetEase media exceeds its byte limit")
                    yield chunk
            if length is not None and remaining:
                raise MediaUnavailable("Incomplete NetEase media body")
        except httpx2.HTTPError:
            raise MediaUnavailable("NetEase media stream failed") from None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            async with asyncio.timeout_at(self._deadline):
                await super().__call__(scope, receive, send)
        except TimeoutError:
            raise MediaUnavailable("NetEase media stream timed out") from None
        finally:
            with CancelScope(shield=True):
                try:
                    await self._body.aclose()
                finally:
                    await self._upstream.aclose()
