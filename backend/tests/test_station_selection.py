import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wanwan.main import create_app
from wanwan.modules.station.models import load_snapshot
from wanwan.modules.station.repository import StationUnavailable
from wanwan.modules.station.service import StationSelectionCache


def test_serves_public_selection_in_snapshot_order(tmp_path: Path) -> None:
    first = {
        "source": "netease",
        "id": "sample_1",
        "name": "测试选曲",
        "artist": "",
        "album": "",
        "pic": "",
        "duration": 120000,
    }
    songs = [first, {**first, "source": "tencent", "id": "sample-2", "duration": 0}]
    snapshot = tmp_path / "selection.json"
    snapshot.write_text(
        json.dumps({"songs": songs}, ensure_ascii=False), encoding="utf-8"
    )

    with TestClient(create_app(snapshot)) as client:
        response = client.get("/api/station-selection")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "public, max-age=30"
        assert response.json() == {"songs": songs}
        assert client.get("/api/health").json() == {"ok": True}


@pytest.mark.parametrize(
    "contents", [None, "{broken", '{"songs": []}', '{"songs": [{}]}']
)
def test_rejects_missing_or_invalid_snapshot(
    tmp_path: Path, contents: str | None
) -> None:
    snapshot = tmp_path / "selection.json"
    if contents is not None:
        snapshot.write_text(contents, encoding="utf-8")

    with (
        pytest.raises(
            RuntimeError, match="Unable to load a valid station selection snapshot"
        ),
        TestClient(create_app(snapshot)),
    ):
        pytest.fail("invalid snapshot must prevent startup")


def test_failed_live_read_returns_uncached_503(tmp_path: Path) -> None:
    snapshot = tmp_path / "selection.json"
    snapshot.write_text(
        '{"songs":[{"source":"netease","id":"test","name":"Demo",'
        '"artist":"","album":"","pic":"","duration":null}]}',
        encoding="utf-8",
    )
    app = create_app(snapshot)

    def unavailable() -> None:
        raise StationUnavailable("internal diagnostic")

    with TestClient(app) as client:
        app.state.read_station_selection = unavailable
        app.state.check_station_selection = unavailable
        for path in ("/api/health", "/api/station-selection"):
            response = client.get(path)
            assert response.status_code == 503
            assert response.headers["cache-control"] == "no-store"
            assert response.json() == {"detail": "选曲暂不可用"}


def test_station_cache_refreshes_and_backs_off_after_failed_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = tmp_path / "selection.json"
    snapshot.write_text(
        '{"songs":[{"source":"netease","id":"test","name":"Demo",'
        '"artist":"","album":"","pic":"","duration":null}]}',
        encoding="utf-8",
    )
    selection = load_snapshot(snapshot)
    now = 0.0
    calls = 0

    def read():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise StationUnavailable("unavailable")
        return selection

    monkeypatch.setattr("wanwan.modules.station.service.monotonic", lambda: now)
    cache = StationSelectionCache(read)
    assert cache.read() == selection
    now = 4.0
    assert cache.read() == selection and calls == 1
    now = 5.0
    with pytest.raises(StationUnavailable):
        cache.read()
    with pytest.raises(StationUnavailable):
        cache.read()
    assert calls == 2
    now = 6.0
    assert cache.read() == selection and calls == 3
