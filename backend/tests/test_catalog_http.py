import json

import pytest
from fastapi.testclient import TestClient

from wanwan.infrastructure.providers.netease_toplist import ToplistUpstreamError
from wanwan.main import create_app

_PATH = "/internal/catalog/netease-hot"
_TOKEN = "local-test-catalog-token-unused-outside-test"
_TOPLIST = {
    "id": "3778678",
    "name": "榜单夹具",
    "songs": [
        {"id": "1", "source": "netease", "name": "测试歌曲", "artist": "测试歌手"}
    ],
}


@pytest.fixture
def station_snapshot(tmp_path):
    song = {**_TOPLIST["songs"][0], "album": "", "pic": "", "duration": 120000}
    path = tmp_path / "station.json"
    path.write_text(json.dumps({"songs": [song]}), encoding="utf-8")
    return path


def test_internal_toplist_is_disabled_without_token(monkeypatch, station_snapshot):
    monkeypatch.delenv("WANWAN_INTERNAL_CATALOG_TOKEN", raising=False)
    with TestClient(create_app(station_snapshot)) as client:
        assert client.get(_PATH).status_code == 404


def test_internal_toplist_requires_service_bearer_and_returns_metadata(
    monkeypatch, station_snapshot
):
    monkeypatch.setenv("WANWAN_INTERNAL_CATALOG_TOKEN", _TOKEN)
    loads = []

    def load(_client):
        loads.append(True)
        return _TOPLIST

    monkeypatch.setattr("wanwan.modules.catalog.setup.load_toplist", load)
    with TestClient(create_app(station_snapshot)) as client:
        assert client.get(_PATH).status_code == 401
        assert not loads
        headers = {"Authorization": f"Bearer {_TOKEN}"}
        response = client.get(_PATH, headers=headers)
        assert response.status_code == 200
        assert response.json() == _TOPLIST
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Wanwan-Toplist-Fresh"] == "1"
        assert response.headers["X-Wanwan-Toplist-Updated-At"].startswith(
            response.headers["X-Wanwan-Toplist-Date"]
        )
        assert client.get(_PATH, headers=headers).status_code == 200
        assert loads == [True]


def test_internal_toplist_returns_502_when_first_load_fails(
    monkeypatch, station_snapshot
):
    monkeypatch.setenv("WANWAN_INTERNAL_CATALOG_TOKEN", _TOKEN)

    def unavailable(_client):
        raise ToplistUpstreamError("fixture failure")

    monkeypatch.setattr("wanwan.modules.catalog.setup.load_toplist", unavailable)
    with TestClient(create_app(station_snapshot)) as client:
        response = client.get(_PATH, headers={"Authorization": f"Bearer {_TOKEN}"})
    assert response.status_code == 502
    assert response.headers["Cache-Control"] == "no-store"
