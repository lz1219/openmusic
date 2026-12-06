from fastapi import FastAPI
from fastapi.testclient import TestClient

from wanwan.modules.site.api import router


def test_public_site_endpoints_have_stable_defaults(monkeypatch) -> None:
    monkeypatch.setenv("WANWAN_PUBLIC_ORIGIN", "https://music.example/")
    monkeypatch.setenv("WANWAN_RELEASE_VERSION", "v1.2.3")
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    setup = client.get("/api/setup/status")
    assert setup.status_code == 200
    assert setup.json() == {"setupRequired": False}

    seo = client.get("/api/site-seo")
    assert seo.status_code == 200
    assert seo.json()["siteName"] == "万万"
    assert seo.json()["canonicalUrl"] == "https://music.example"

    announcement = client.get("/api/site-announcement")
    assert announcement.json() == {
        "enabled": False,
        "id": "",
        "title": "站点公告",
        "text": "",
    }
    assert client.get("/api/donations").json() == {"donations": []}
    version = client.get("/api/app-version")
    assert version.status_code == 200
    assert version.json()["buildId"] == "v1.2.3"
    assert version.json()["forcePrompt"] is False


def test_site_announcement_requires_text_and_stable_id(monkeypatch) -> None:
    monkeypatch.setenv("WANWAN_ANNOUNCEMENT_ID", "release-1")
    monkeypatch.setenv("WANWAN_ANNOUNCEMENT_TITLE", "维护")
    monkeypatch.setenv("WANWAN_ANNOUNCEMENT_TEXT", "今晚维护")
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get("/api/site-announcement")
    assert response.json() == {
        "enabled": True,
        "id": "release-1",
        "title": "维护",
        "text": "今晚维护",
    }


def test_logged_in_compatibility_routes_return_disabled_states() -> None:
    class Auth:
        @staticmethod
        def require_signed_account(_request, _body):
            return "acct_fixture12345678"

    app = FastAPI()
    app.state.account_session_endpoint = Auth()
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/api/auth/human-challenge").json()["pending"] is False
    assert client.get("/api/permanent-decisions/pending").json() == {"notices": []}
    assert client.get("/api/error-reports/pending-solutions").json() == {
        "solutions": []
    }
    assert (
        client.get("/api/music/quality-capabilities").json()["svipQualityEnabled"]
        is False
    )

    for provider in ("linuxdo", "github", "wechat-uin"):
        assert client.get(f"/api/auth/{provider}/status").json() == {
            "enabled": False,
            "bound": None,
        }
    assert client.get("/api/chat/upload-config").json() == {"enabled": False}
    assert client.get("/api/chat/sticker-search-config").json() == {"enabled": False}
