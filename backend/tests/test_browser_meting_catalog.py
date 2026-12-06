import asyncio
import json
from base64 import urlsafe_b64decode

import httpx2
import pytest
from fastapi import FastAPI

from wanwan.infrastructure.providers.meting_catalog import (
    CatalogPicture,
    MetingCatalogSettings,
    MetingCatalogUnavailable,
    PublicMetingCatalog,
)
from wanwan.modules.catalog.api import meting_router
from wanwan.modules.catalog.browser_metadata import catalog_songs

_COVER = "https://p2.music.126.net/hash==/123.jpg?param=96y96"
_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
    "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
)


async def _call(handler, action, params=None, *args):
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), follow_redirects=True
    ) as client:
        service = PublicMetingCatalog(
            MetingCatalogSettings("https://meting.invalid", "test-token"), client
        )
        return await getattr(service, action)(
            {"id": "12"} if params is None else params, *args
        )


def test_song_signing_and_shadow_contracts():
    raw = b'[ {"id":12,"url":"https://meting.invalid/play"} ]'
    lyric = "[00:00.00]歌词"
    claims = []

    def handle(request):
        assert request.url.path == "/api"
        assert request.headers["Authorization"] == "Bearer test-token"
        encoded = request.headers["X-OpenMusic-Assertion"]
        claims.append(
            json.loads(urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        )
        assert request.headers["X-OpenMusic-Signature"]
        query = dict(request.url.params)
        operation = query.pop("type")
        assert query == {"server": "netease", "id": "12"}
        if operation == "lrc":
            return httpx2.Response(200, text=lyric)
        if operation == "url":
            return httpx2.Response(
                302, headers={"location": "https://m701.music.126.net/track.mp3"}
            )
        assert operation in {"song", "search"}
        return httpx2.Response(200, content=raw)

    assert asyncio.run(_call(handle, "song", {"id": "12"}, "acct_fixture")) == raw
    assert asyncio.run(_call(handle, "search")) == raw
    assert asyncio.run(_call(handle, "lyrics")) == lyric
    assert asyncio.run(_call(handle, "playback")) == (
        "https://m701.music.126.net/track.mp3",
        "meting.invalid",
    )
    assert [item["sub"] for item in claims] == ["acct_fixture"] + [
        "openmusic:system"
    ] * 3


def test_no_url_playback_preserves_body_and_shadow_still_returns_502():
    raw = b'{ "error": "no url" }\n'

    def handle(_request):
        return httpx2.Response(403, content=raw)

    assert asyncio.run(_call(handle, "playback")) == (raw.decode(), "meting.invalid")

    async def route():
        app = FastAPI()
        app.include_router(meting_router)
        app.state.catalog_authorization = b"Bearer test"
        app.state.meting_configuration_proof = b"proof"
        async with (
            httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as upstream,
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app)) as internal,
        ):
            app.state.meting_catalog = PublicMetingCatalog(
                MetingCatalogSettings("https://meting.invalid", "test-token"), upstream
            )
            return await internal.get(
                "http://catalog.invalid/internal/catalog/netease-playback?id=12",
                headers={
                    "Authorization": "Bearer test",
                    "X-Wanwan-Meting-Configuration": "proof",
                },
            )

    response = asyncio.run(route())
    assert response.status_code == 502
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (403, b"no url"),
        (403, b'{"error":"denied"}'),
        (403, b'{"error":"private","error":"no url"}'),
        (403, b'{"error":"no url","token":"private"}'),
        (429, b'{"error":"no url"}'),
    ],
)
def test_playback_does_not_accept_other_upstream_failures(status, body):
    with pytest.raises(MetingCatalogUnavailable, match="unavailable"):
        asyncio.run(
            _call(lambda _request: httpx2.Response(status, content=body), "playback")
        )


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            httpx2.Response(302, headers={"location": _COVER}),
            CatalogPicture(redirect_url=_COVER),
        ),
        (httpx2.Response(200, text=f"@{_COVER}"), CatalogPicture(redirect_url=_COVER)),
        (
            httpx2.Response(
                200, headers={"content-type": "Image/PNG; charset=binary"}, content=_PNG
            ),
            CatalogPicture(data=_PNG, media_type="image/png"),
        ),
    ],
)
def test_picture_returns_one_result_without_following_redirects(response, expected):
    calls = []

    def handle(request):
        calls.append(request.url.host)
        assert dict(request.url.params) == {
            "server": "netease",
            "type": "pic",
            "id": "12",
            "size": "96",
        }
        assert request.headers["accept-encoding"] == "identity"
        return response

    assert asyncio.run(_call(handle, "picture", {"id": "12", "size": "96"})) == expected
    assert calls == ["meting.invalid"]


@pytest.mark.parametrize(
    "url",
    [
        "http://p2.music.126.net/a.jpg",
        "https://127.0.0.1/a.jpg",
        "https://p2.music.126.net.evil.invalid/a.jpg",
        "https://p2.music.126.net@evil.invalid/a.jpg",
        "https://p2.music.126.net:444/a.jpg",
        "https://p2.music.126.net/a.svg",
        "https://p2.music.126.net/a.jpg?token=private",
        "//p2.music.126.net/a.jpg",
        "https://p2.music.126.net/%2e%2e/a.jpg",
    ],
)
def test_picture_and_metadata_share_cover_policy(url):
    def handle(_request):
        return httpx2.Response(302, headers={"location": url})

    with pytest.raises(MetingCatalogUnavailable, match="unsafe URL"):
        asyncio.run(_call(handle, "picture"))
    assert catalog_songs(json.dumps([{"id": 12, "pic": url}]).encode())[0]["pic"] == ""


class _OversizedImage(httpx2.AsyncByteStream):
    closed = False

    async def __aiter__(self):
        yield _PNG
        for _ in range(64):
            yield b"x" * 65536

    async def aclose(self):
        self.closed = True


def test_picture_bounds_streamed_body_and_closes_on_failure():
    stream = _OversizedImage()

    def handle(_request):
        return httpx2.Response(
            200, headers={"content-type": "image/png"}, stream=stream
        )

    with pytest.raises(MetingCatalogUnavailable, match="size limit"):
        asyncio.run(_call(handle, "picture"))
    assert stream.closed


@pytest.mark.parametrize(
    ("operation", "status", "media_type", "body", "message"),
    [
        ("song", 403, "application/json", b'{"error":"private"}', "unavailable"),
        ("song", 302, "text/plain", b"", "unavailable"),
        ("picture", 200, "image/svg+xml", b"<svg/>", "unsupported type"),
        ("picture", 200, "image/png", b"<html>login</html>", "does not match"),
        ("picture", 206, "image/png", _PNG, "unexpected status"),
    ],
)
def test_response_failures_are_mapped(operation, status, media_type, body, message):
    def handle(_request):
        return httpx2.Response(
            status, headers={"content-type": media_type}, content=body
        )

    with pytest.raises(MetingCatalogUnavailable, match=message):
        asyncio.run(_call(handle, operation))


def test_invalid_browser_parameters_stop_before_transport():
    def handle(_request):
        pytest.fail("unexpected upstream request")

    with pytest.raises(ValueError, match="song parameters"):
        asyncio.run(_call(handle, "song", {"id": "12", "type": "url"}))
    with pytest.raises(ValueError, match="picture parameters"):
        asyncio.run(_call(handle, "picture", {"id": "12", "size": "65536"}))


def test_browser_projection_uses_client_fields_and_drops_secrets():
    row = {
        "id": None,
        "songId": " 12 ",
        "title": "歌",
        "author": [{"name": "甲", "cookie": "private"}, "乙", {}],
        "album_name": "专辑",
        "pic": "http://127.0.0.1/api?type=pic&id=34&token=private",
        "cover": _COVER,
        "dt": 1250.5,
        "url": "https://p2.music.126.net/track.mp3",
        "lyrics": "private",
        "lrc": "private",
        "token": "private",
    }
    expected = {
        "id": "12",
        "name": "歌",
        "artist": "甲 / 乙",
        "album": "专辑",
        "pic": _COVER,
        "duration": 1251,
    }
    assert catalog_songs(json.dumps(row).encode(), single=True) == [expected]
    resolver = {
        "url": "http://127.0.0.1/api?server=netease&type=url&id=23&token=private",
        "duration": True,
    }
    body = json.dumps([row, resolver, {"mid": 34}, {"id": "invalid"}]).encode()
    assert catalog_songs(body) == [
        expected,
        {"id": "23", "name": "未知歌曲", "artist": "未知歌手", "album": "", "pic": ""},
        {"id": "34", "name": "未知歌曲", "artist": "未知歌手", "album": "", "pic": ""},
    ]
    assert catalog_songs(body, single=True) == [expected]
    assert catalog_songs(b"[]", single=True) == []


@pytest.mark.parametrize(
    "body", [b"not json", b'{"error":"private"}', b"[false]", b"\xff"]
)
def test_invalid_metadata_maps_to_catalog_unavailable(body):
    with pytest.raises(MetingCatalogUnavailable) as error:
        catalog_songs(body)
    assert "private" not in str(error.value)


def test_kugou_source_adapter_keeps_fixed_operations():
    seen = []

    def handle(request):
        query = dict(request.url.params)
        seen.append((query.get("server"), query.get("type"), query.get("id")))
        if query.get("type") == "song":
            return httpx2.Response(200, json=[{"id": query.get("id"), "title": "万万"}])
        if query.get("type") == "url":
            return httpx2.Response(
                200,
                json={"url": "http://fs.youthandroid2.kugou.com/song.mp3"},
            )
        return httpx2.Response(200, text="[00:00.00]歌词")

    async def scenario():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
            service = PublicMetingCatalog(
                MetingCatalogSettings("https://meting.invalid", "test-token"), client
            )
            raw = await service.source_song("kugou", {"id": "abc123"}, "acct")
            assert json.loads(raw) == [{"id": "abc123", "title": "万万"}]
            assert (await service.source_playback("kugou", "abc123", "acct"))[
                0
            ].startswith('{"url":"http://fs.youthandroid2.kugou.com')
            assert await service.source_lyrics("kugou", "abc123", "acct") == (
                "[00:00.00]歌词"
            )

    asyncio.run(scenario())
    assert seen == [
        ("kugou", "song", "abc123"),
        ("kugou", "url", "abc123"),
        ("kugou", "lrc", "abc123"),
    ]
