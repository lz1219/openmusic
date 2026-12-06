import asyncio
from unittest.mock import patch

import fakeredis
import httpx2
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import ClientDisconnect

from wanwan.modules.catalog import media
from wanwan.modules.catalog.media import (
    MediaTicketInvalid,
    MediaUnavailable,
    RedisMediaTickets,
    normalize_kugou_stream_url,
    normalize_netease_stream_url,
    normalize_stream_url,
    stream_netease_media,
)

URL = "https://m701.music.126.net/song.mp3?signature=example"
KUGOU_URL = "http://fs.youthandroid2.kugou.com/song.mp3?signature=example"


@pytest.mark.parametrize(
    "candidate",
    [
        "https://m701.music.126.net.attacker.test/song.mp3",
        "https://p1.music.126.net/song.mp3",
        "https://music.163.com/song/media/outer/url?id=1",
        "https://127.0.0.1/song.mp3",
        "https://[::1]/song.mp3",
        "https://user:secret@m701.music.126.net/song.mp3",
        "https://m701.music.126.net:/song.mp3",
        "https://m701.music.126.net:8443/song.mp3",
        "https://m701.music.126.net./song.mp3",
        "https://m701.music.126.net\\@other.test/song.mp3",
        "https://m701.music.126.net/\nsong.mp3",
        "https://m701.music.126.net/song.mp3#fragment",
    ],
)
def test_stream_url_rejects_hosts_and_ambiguous_urls(candidate):
    assert normalize_netease_stream_url(candidate) is None


@pytest.mark.parametrize("decode_responses", [False, True])
def test_ticket_scope_lifetime_and_invalid_records(decode_responses):
    redis = fakeredis.FakeRedis(decode_responses=decode_responses)
    tickets = RedisMediaTickets(redis)
    raw_url = "http://M701.music.126.net:80/song.mp3?signature=example"
    assert normalize_netease_stream_url(raw_url) == URL
    ticket = tickets.issue("account", "device", raw_url)
    (key,) = redis.keys("*")
    assert ticket not in (key if isinstance(key, str) else key.decode())
    assert 1199 <= redis.ttl(key) <= 1200
    assert tickets.resolve(ticket, "account", "device") == URL
    assert tickets.resolve(ticket, "account", "device") == URL
    for account, session in [
        ("other", "device"),
        ("account", "other"),
        ("account", ""),
    ]:
        with pytest.raises(MediaTicketInvalid):
            tickets.resolve(ticket, account, session)
    redis.expire(key, 0)
    with pytest.raises(MediaTicketInvalid):
        tickets.resolve(ticket, "account", "device")
    redis.set(key, '["account","device","https://example.test/song.mp3"]')
    with pytest.raises(MediaTicketInvalid):
        tickets.resolve(ticket, "account", "device")
    with pytest.raises(MediaUnavailable):
        tickets.issue("account", "device", "https://example.test/song.mp3")


def test_ticket_collision_and_redis_failure():
    redis = fakeredis.FakeRedis()
    tickets = RedisMediaTickets(redis)
    existing = tickets.issue("account", "device", URL)
    replacement = "A" * 43
    with patch.object(media, "token_urlsafe", side_effect=[existing, replacement]):
        assert tickets.issue("other", "device", URL, ttl_seconds=10) == replacement
    assert tickets.resolve(existing, "account", "device") == URL
    assert redis.ttl(media._ticket_key(replacement)) in {9, 10}
    for method, invoke in [
        ("get", lambda: tickets.resolve(existing, "account", "device")),
        ("set", lambda: tickets.issue("account", "device", URL)),
    ]:
        with (
            patch.object(redis, method, side_effect=RedisConnectionError),
            pytest.raises(MediaUnavailable),
        ):
            invoke()


class TrackedStream(httpx2.AsyncByteStream):
    def __init__(self, *chunks, stall=False):
        self.chunks = chunks
        self.stall = stall
        self.reads = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk
        if self.stall:
            await asyncio.Event().wait()

    async def aclose(self):
        await asyncio.sleep(0)
        self.closed = True


async def render(response, messages, *, disconnect=False):
    async def send(message):
        if disconnect and message["type"] == "http.response.body":
            raise OSError("Client disconnected")
        messages.append(message)

    await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send)


@pytest.mark.parametrize(
    ("range_header", "status", "content_range", "head"),
    [
        (None, 200, None, False),
        ("bytes=2-5", 206, "bytes 2-5/6", False),
        ("bytes=2-", 206, "bytes 2-5/6", True),
        ("bytes=-4", 206, "bytes 2-5/6", False),
        ("bytes=99-", 416, "bytes */6", False),
    ],
)
def test_stream_ranges_headers_and_head(range_header, status, content_range, head):
    stream = TrackedStream(b"ab", b"cd")

    def upstream(request):
        assert str(request.url) == URL
        assert request.method == ("HEAD" if head else "GET")
        assert request.headers.get("range") == range_header
        assert request.headers["accept-encoding"] == "identity"
        assert not {"cookie", "referer", "authorization"} & request.headers.keys()
        headers = {
            "Content-Type": "text/html" if status == 416 else "audio/mpeg",
            "Content-Length": "4",
            "Accept-Ranges": "bytes",
            "Cache-Control": "public",
            "Set-Cookie": "upstream=example",
        }
        if content_range is not None:
            headers["Content-Range"] = content_range
        return httpx2.Response(status, headers=headers, stream=stream)

    async def run():
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(upstream),
            cookies={"secret": "example"},
            headers={"Referer": "https://example.test"},
            auth=("username", "password"),
        ) as client:
            response = await stream_netease_media(client, URL, range_header, head=head)
            assert response.status_code == status
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["accept-ranges"] == "bytes"
            assert response.headers.get("content-range") == content_range
            assert "set-cookie" not in response.headers
            assert stream.reads == 0
            messages = []
            await render(response, messages)
            body = b"".join(message.get("body", b"") for message in messages)
            if head or status == 416:
                assert body == b""
                assert stream.reads == 0
            else:
                assert body == b"abcd"
            assert response.headers["content-length"] == ("0" if status == 416 else "4")
            assert stream.closed

    asyncio.run(run())


def test_invalid_range_and_url_never_contact_upstream():
    def upstream(request):
        pytest.fail("Unexpected upstream request")

    async def run():
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(upstream)
        ) as client:
            for header in ("bytes=1-2,4-5", "bytes=-", "bytes=-0", "bytes=3-2", "x=0-"):
                assert (
                    await stream_netease_media(client, URL, header)
                ).status_code == 416
            with pytest.raises(MediaUnavailable):
                await stream_netease_media(client, "https://example.test", None)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (302, {"Location": "https://m801.music.126.net/other.mp3"}),
        (200, {"Content-Type": "text/html"}),
        (200, {"Content-Type": "audio/mpeg", "Content-Encoding": "gzip"}),
        (200, {"Content-Type": "audio/mpeg", "Content-Length": "999999999"}),
        (206, {"Content-Type": "audio/mpeg", "Content-Range": "bytes 0-3/8"}),
        (206, {"Content-Type": "audio/mpeg", "Content-Range": "bytes 2-5/5"}),
        (
            206,
            {
                "Content-Type": "audio/mpeg",
                "Content-Range": "bytes 2-5/6",
                "Content-Length": "3",
            },
        ),
        (416, {"Content-Range": "bytes 2-5/6"}),
    ],
)
def test_invalid_upstream_is_closed_without_reading(status, headers):
    stream = TrackedStream(b"abcd")
    requests = []

    def upstream(request):
        requests.append(request)
        return httpx2.Response(status, headers=headers, stream=stream)

    async def run():
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(upstream), follow_redirects=True
        ) as client:
            with pytest.raises(MediaUnavailable):
                await stream_netease_media(client, URL, "bytes=2-5")
        assert len(requests) == 1
        assert stream.closed
        assert stream.reads == 0

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["overflow", "short", "timeout", "disconnect"])
def test_stream_closes_on_interruption(monkeypatch, mode):
    monkeypatch.setattr(media, "_MAX_MEDIA_BYTES", 4)
    if mode == "timeout":
        monkeypatch.setattr(media, "_STREAM_TIMEOUT", 0.02)
    stream = (
        TrackedStream(b"abc", b"de")
        if mode == "overflow"
        else TrackedStream(b"abc", stall=mode == "timeout")
    )
    headers = {"Content-Type": "audio/mpeg"}
    if mode == "short":
        headers["Content-Length"] = "4"

    async def run():
        transport = httpx2.MockTransport(
            lambda request: httpx2.Response(200, headers=headers, stream=stream)
        )
        async with httpx2.AsyncClient(transport=transport) as client:
            response = await stream_netease_media(client, URL, None)
            messages = []
            error = ClientDisconnect if mode == "disconnect" else MediaUnavailable
            with pytest.raises(error):
                await render(response, messages, disconnect=mode == "disconnect")
            assert stream.closed
            assert all(message.get("body") != b"de" for message in messages)
            assert not any(message.get("more_body") is False for message in messages)

    asyncio.run(run())


def test_disconnect_notification_closes_stalled_stream():
    stream = TrackedStream(b"abc", stall=True)

    async def run():
        first_chunk = asyncio.Event()

        async def send(message):
            if message.get("body") == b"abc":
                first_chunk.set()

        async def receive():
            await first_chunk.wait()
            return {"type": "http.disconnect"}

        transport = httpx2.MockTransport(
            lambda request: httpx2.Response(
                200, headers={"Content-Type": "audio/mpeg"}, stream=stream
            )
        )
        async with httpx2.AsyncClient(transport=transport) as client:
            response = await stream_netease_media(client, URL, None)
            async with asyncio.timeout(1):
                await response(
                    {"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send
                )
            assert stream.closed

    asyncio.run(run())


def test_upstream_header_timeout(monkeypatch):
    monkeypatch.setattr(media, "_HEADER_TIMEOUT", 0.02)

    async def upstream(request):
        await asyncio.Event().wait()

    async def run():
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(upstream)
        ) as client:
            with pytest.raises(MediaUnavailable):
                await stream_netease_media(client, URL, None)

    asyncio.run(run())


@pytest.mark.parametrize(
    "candidate",
    [
        "https://kugou.com.attacker.test/song.mp3",
        "https://127.0.0.1/song.mp3",
        "https://user:secret@fs.youthandroid2.kugou.com/song.mp3",
        "https://fs.youthandroid2.kugou.com:8443/song.mp3",
        "http://fs.youthandroid2.kugou.com/song.mp3#fragment",
    ],
)
def test_kugou_stream_url_rejects_ambiguous_or_untrusted_hosts(candidate):
    assert normalize_kugou_stream_url(candidate) is None


def test_kugou_ticket_keeps_only_allowlisted_http_cdn():
    redis = fakeredis.FakeRedis()
    tickets = RedisMediaTickets(redis)
    assert normalize_stream_url(KUGOU_URL) == KUGOU_URL
    ticket = tickets.issue("account", "device", KUGOU_URL)
    assert tickets.resolve(ticket, "account", "device") == KUGOU_URL
