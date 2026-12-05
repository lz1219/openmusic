from contextlib import asynccontextmanager

import fakeredis
import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from test_account_session_http import HEADERS, ORIGIN, isolated_app, register, sign  # noqa: F401
from test_catalog_http import _TOPLIST, station_snapshot  # noqa: F401

from wanwan.infrastructure.providers.meting_catalog import PublicMetingCatalog
from wanwan.infrastructure.providers.netease_playlists import NeteasePlaylistDetails
from wanwan.main import create_app
from wanwan.modules.accounts.email_code_limits import RedisEmailCodeLimiter
from wanwan.modules.catalog.media import RedisMediaTickets


@pytest.fixture
def browser_catalog(monkeypatch, station_snapshot, isolated_app):  # noqa: F811
    auth_app, codes = isolated_app
    upstream = []
    details_requests = []

    def meting(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["authorization"] == "Bearer test-meting-token"
        assert request.headers["x-openmusic-signature"]
        assert "cookie" not in request.headers
        upstream.append(request.url.params["type"])
        match request.url.params["type"]:
            case "search_playlist":
                assert request.url.params["id"] == "夜晚"
                return httpx2.Response(
                    200,
                    json=[
                        {
                            "id": 3778678,
                            "title": "夜晚歌单",
                            "user": {"nickname": "创作者"},
                            "song_count": "25",
                            "play_count": 133,
                            "pic": "https://p1.music.126.net/mock.jpg",
                            "cookie": "fixture-only",
                            "url": "https://hidden.invalid",
                        },
                        {"id": "invalid"},
                    ],
                )
            case "playlist":
                playlist_id = request.url.params["id"]
                if playlist_id == "7003":
                    return httpx2.Response(500)
                if playlist_id == "7002":
                    return httpx2.Response(200, json=[])
                return httpx2.Response(
                    200,
                    json=[
                        {
                            "id": "258",
                            "title": "第一首",
                            "url": "https://hidden.invalid",
                        },
                        False,
                        {"id": "106", "title": "最后一首", "duration": 200000},
                    ],
                )
            case "pic":
                return httpx2.Response(
                    302, headers={"location": "https://p1.music.126.net/mock.jpg"}
                )
            case "url":
                if request.url.params["id"] == "2":
                    return httpx2.Response(403, json={"error": "no url"})
                if request.url.params["id"] == "3":
                    return httpx2.Response(200, json={"url": "http://127.0.0.1/track"})
                return httpx2.Response(
                    200,
                    json={
                        "url": "https://m701.music.126.net/mock.mp3",
                        "quality": "320k",
                    },
                )
            case "lrc":
                return httpx2.Response(200, text="[00:00.00]测试歌词")
            case _:
                rows = [
                    {
                        "id": "1",
                        "name": "测试歌曲",
                        "artist": ["测试歌手"],
                        "pic": "https://p1.music.126.net/mock.jpg",
                        "url": "https://hidden.invalid",
                    }
                ]
                if request.url.params["type"] == "search":
                    rows.append({"id": "invalid"})
                return httpx2.Response(200, json=rows)

    def audio(request: httpx2.Request) -> httpx2.Response:
        assert request.url == "https://m701.music.126.net/mock.mp3"
        assert {"cookie", "referer", "authorization"}.isdisjoint(request.headers)
        headers = {"Content-Type": "audio/mpeg", "Accept-Ranges": "bytes"}
        if request.method == "HEAD":
            return httpx2.Response(200, headers={**headers, "Content-Length": "6"})
        assert request.headers.get("range") == "bytes=1-3"
        return httpx2.Response(
            206,
            headers={**headers, "Content-Range": "bytes 1-3/6", "Content-Length": "3"},
            stream=httpx2.ByteStream(b"bcd"),
        )

    @asynccontextmanager
    async def open_meting(settings):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(meting)) as client:
            yield PublicMetingCatalog(settings, client)

    def details_upstream(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "music.163.com"
        assert request.url.path == "/api/playlist/detail"
        assert {"authorization", "cookie"}.isdisjoint(request.headers)
        identifier = request.url.params["id"]
        details_requests.append(identifier)
        if identifier not in {"3778678", "19723756", "123456"}:
            return httpx2.Response(404)
        body = (
            '{"code":200,"result":{"id":'
            + identifier
            + ',"name":"Fixture","trackCount":5}}'
        )
        return httpx2.Response(200, stream=httpx2.ByteStream(body.encode()))

    @asynccontextmanager
    async def open_details():
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(details_upstream)
        ) as client:
            yield NeteasePlaylistDetails(client)

    monkeypatch.setenv("WANWAN_BROWSER_CATALOG_ENABLED", "1")
    monkeypatch.setenv("WANWAN_PUBLIC_METING_BASE_URL", "https://meting.invalid")
    monkeypatch.setenv("WANWAN_PUBLIC_METING_TOKEN", "test-meting-token")
    monkeypatch.setenv("WANWAN_CURATED_NETEASE_PLAYLIST_IDS", "3778678,19723756")
    monkeypatch.delenv("WANWAN_INTERNAL_CATALOG_TOKEN", raising=False)
    monkeypatch.setattr("wanwan.main.open_meting_catalog", open_meting)
    monkeypatch.setattr("wanwan.main.open_playlist_details", open_details)
    monkeypatch.setattr(
        "wanwan.modules.catalog.setup.load_toplist", lambda _c: _TOPLIST
    )
    redis = fakeredis.FakeRedis()
    audio_client = httpx2.AsyncClient(transport=httpx2.MockTransport(audio))
    app = create_app(
        station_snapshot,
        email_code_endpoint=auth_app.state.email_code_endpoint,
        account_session_endpoint=auth_app.state.account_session_endpoint,
        media_tickets=RedisMediaTickets(redis),
        browser_catalog_limit=RedisEmailCodeLimiter(redis, b"x" * 32).reserve_catalog,
        audio_client=audio_client,
    )
    return app, codes, upstream, details_requests


def test_catalog_browser_contract_and_stream_is_device_bound(browser_catalog):
    app, codes, upstream, _ = browser_catalog
    key_a = ec.generate_private_key(ec.SECP256R1())
    key_b = ec.generate_private_key(ec.SECP256R1())
    with (
        TestClient(app, base_url=ORIGIN, client=("192.0.2.12", 2040)) as a,
        TestClient(app, base_url=ORIGIN, client=("192.0.2.13", 2040)) as b,
    ):
        search = "/api/meting?server=netease&type=search&id=demo&offset=0&limit=20"
        assert a.get(search).json()["code"] == "ACCOUNT_AUTH_REQUIRED"
        assert a.get(f"{search}&id=injected").status_code == 400
        assert a.get(f"{search}&cookie=injected").status_code == 400
        assert a.get(search.replace("netease", "tencent")).status_code == 503
        assert a.get("/internal/catalog/netease-hot").status_code == 404
        assert not upstream
        picture = a.get(
            "/api/meting?server=netease&type=pic&id=1&size=100",
            follow_redirects=False,
        )
        assert picture.headers["Location"] == "https://p1.music.126.net/mock.jpg"
        assert picture.headers["Referrer-Policy"] == "no-referrer"
        alice = register(a, codes, "catalog-a@qq.com", key_a)
        register(b, codes, "catalog-b@qq.com", key_b)
        sid = alice["session"]["sessionId"]

        def signed(path):
            return a.get(path, headers=sign(key_a, path, b"", sid, method="GET"))

        assert a.get(search).json()["code"] == "ACCOUNT_DEVICE_PROOF_REQUIRED"
        found = signed(search)
        assert found.status_code == 200
        assert found.headers["X-OpenMusic-Upstream-Count"] == "2"
        assert len(found.headers["X-OpenMusic-Upstream-Page"]) == 64
        assert found.json() == [
            {
                "id": "1",
                "name": "测试歌曲",
                "artist": "测试歌手",
                "album": "",
                "pic": "https://p1.music.126.net/mock.jpg",
            }
        ]
        assert (
            signed("/api/meting?server=netease&type=song&id=1").json() == found.json()
        )
        assert "测试歌词" in signed("/api/meting?server=netease&type=lrc&id=1").text
        assert signed("/api/music/sources").json()[0]["id"] == "netease"
        toplist = signed("/api/music/toplist/netease?limit=1")
        assert toplist.json() == _TOPLIST
        assert toplist.headers["X-Wanwan-Toplist-Fresh"] == "1"

        missing = signed("/api/meting?server=netease&type=url&id=2")
        assert missing.status_code == 403 and missing.json() == {"error": "no url"}
        assert signed("/api/meting?server=netease&type=url&id=3").status_code == 502
        playback = signed("/api/meting?server=netease&type=url&id=1").json()
        stream = playback["url"]
        assert stream.startswith(f"{ORIGIN}/api/music/stream/")
        assert "126.net" not in stream
        assert b.get(stream).status_code == 404
        assert a.head(stream).headers["Content-Length"] == "6"
        assert (
            a.get(stream, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 404
        )
        assert a.get(stream, headers={"Range": "bytes=0-1,2-3"}).status_code == 416
        response = a.get(stream, headers={"Range": "bytes=1-3"})
        assert response.status_code == 206
        assert response.headers["Content-Range"] == "bytes 1-3/6"
        assert "no-store" in response.headers["Cache-Control"]
        assert response.content == b"bcd"
        assert a.post("/api/auth/logout", headers=HEADERS, json={}).status_code == 200
        assert a.get(stream).status_code == 401


def test_public_playlist_search_preview_and_curated_snapshot(browser_catalog):
    import json

    app, codes, upstream, details_requests = browser_catalog
    key = ec.generate_private_key(ec.SECP256R1())
    path = "/api/music/playlist/import"
    search = "/api/meting?server=netease&type=search_playlist&id=%E5%A4%9C%E6%99%9A"
    with TestClient(app, base_url=ORIGIN, client=("192.0.2.12", 2040)) as browser:
        assert browser.get(search).status_code == 401
        assert (
            browser.post(
                path, json={"platform": "netease", "input": "123456"}
            ).status_code
            == 403
        )
        assert not upstream and not details_requests
        login = register(browser, codes, "playlist@qq.com", key)
        sid = login["session"]["sessionId"]

        def get(url):
            return browser.get(url, headers=sign(key, url, b"", sid, method="GET"))

        def preview(value, platform="netease"):
            body = json.dumps({"platform": platform, "input": value}).encode()
            return browser.post(path, headers=sign(key, path, body, sid), content=body)

        response = get(search)
        assert response.status_code == 200, response.text
        (found,) = response.json()
        assert (found["id"], found["name"], found["creator"], found["trackCount"]) == (
            "3778678",
            "夜晚歌单",
            "创作者",
            25,
        )
        assert "cookie" not in found and "url" not in found
        assert get(search + "&id=other").status_code == 400
        for value in (
            "https://music.163.com.example.invalid/playlist?id=123456",
            "https://music.163.com@private.invalid/playlist?id=123456",
            "https://music.163.com/playlist?id=123456&id=7002",
            "https://music.163.com/song?id=123456",
        ):
            assert preview(value).status_code == 400
        assert not details_requests

        selected = preview("分享歌单：https://music.163.com/#/playlist?id=123456。）")
        assert selected.status_code == 200, selected.text
        imported = selected.json()
        assert imported["name"] == "Fixture"
        assert [song["id"] for song in imported["songs"]] == ["258", "106"]
        assert all(
            song["source"] == "netease" and "url" not in song
            for song in imported["songs"]
        )
        assert imported["total"] == 3 and imported["failed"] == 1
        assert preview("7002").json()["songs"] == []
        assert preview("7003").status_code == 502
        assert preview("123456", "qq").status_code == 503

        query = "/api/music/netease/playlists/meta?ids=19723756,3778678"
        first = get(query)
        second = get(query)
        assert [item["id"] for item in first.json()["playlists"]] == [
            "19723756",
            "3778678",
        ]
        assert first.headers["X-Wanwan-Playlists-Fresh"] == "1"
        assert (
            second.headers["X-Wanwan-Playlists-Updated-At"]
            == first.headers["X-Wanwan-Playlists-Updated-At"]
        )
        assert (
            details_requests.count("19723756") == details_requests.count("3778678") == 1
        )
        assert get(query + "&ids=123456").status_code == 400


def test_browser_playlist_routes_are_disabled_with_the_catalog(
    monkeypatch,
    station_snapshot,  # noqa: F811
):
    monkeypatch.delenv("WANWAN_BROWSER_CATALOG_ENABLED", raising=False)
    with TestClient(create_app(station_snapshot)) as browser:
        assert (
            browser.get(
                "/api/meting?server=netease&type=search_playlist&id=test"
            ).status_code
            == 404
        )
        assert (
            browser.get("/api/music/netease/playlists/meta?ids=3778678").status_code
            == 404
        )
        assert browser.post("/api/music/playlist/import", json={}).status_code == 404
