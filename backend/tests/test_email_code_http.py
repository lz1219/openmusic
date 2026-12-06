import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock
from urllib.parse import parse_qs

import fakeredis
import httpx2
import pytest
from fastapi.testclient import TestClient

from wanwan.infrastructure.providers.turnstile import (
    SITEVERIFY_URL,
    HumanCheckError,
    TurnstileVerifier,
)
from wanwan.main import create_app
from wanwan.modules.accounts.email_code_api import EmailCodeEndpoint
from wanwan.modules.accounts.email_code_limits import (
    EmailCodeLimits,
    RedisEmailCodeLimiter,
)
from wanwan.modules.accounts.email_verification import VerificationReceipt

ORIGIN = "https://music.example.test"
HEADERS = {"Origin": ORIGIN, "X-OpenMusic-Request": "1"}
DATA = {"email": "User@qq.com", "turnstileToken": "sample"}
PATH = "/api/auth/email/code"


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    path = tmp_path / "selected.json"
    path.write_text(
        '{"songs":[{"source":"netease","id":"sample","name":"Sample","artist":"","album":"","pic":"","duration":null}]}',
        encoding="utf-8",
    )
    return path


def test_email_code_requires_explicit_activation(snapshot: Path) -> None:
    with TestClient(create_app(snapshot)) as browser:
        assert browser.post(PATH, headers=HEADERS, json=DATA).status_code == 404


def test_email_code_http_validates_origin_and_bounds_body(snapshot: Path) -> None:
    budget = Mock(return_value=0)
    verifier = Mock()
    sender = Mock(return_value=VerificationReceipt(600, 60))
    app = create_app(
        snapshot,
        email_code_endpoint=EmailCodeEndpoint(ORIGIN, budget, verifier, sender),
    )
    with TestClient(app, client=("192.0.2.10", 50123)) as browser:
        assert (
            browser.post(
                PATH, headers={**HEADERS, "Origin": "https://elsewhere.test"}, json=DATA
            ).status_code
            == 403
        )
        assert (
            browser.post(PATH, headers={"Origin": ORIGIN}, json=DATA).status_code == 403
        )
        assert (
            browser.post(PATH, headers=HEADERS, content="not JSON").status_code == 415
        )
        assert (
            browser.post(
                PATH, headers=HEADERS, json={**DATA, "padding": "x" * 4096}
            ).status_code
            == 413
        )
        invalid = browser.post(
            PATH, headers=HEADERS, json={"turnstileToken": "should-not-be-echoed"}
        )
        assert invalid.status_code == 400 and "should-not-be-echoed" not in invalid.text
        budget.assert_not_called()
        sender.assert_not_called()
        response = browser.post(
            PATH, headers={**HEADERS, "X-Forwarded-For": "198.51.100.1"}, json=DATA
        )
        assert response.json() == {
            "ok": True,
            "expiresInSec": 600,
            "resendAfterSec": 60,
        }
        assert response.headers["Cache-Control"] == "no-store"
        budget.assert_called_once_with("192.0.2.10", "user@qq.com")
        verifier.assert_called_once_with("sample", "192.0.2.10")
        sender.assert_called_once_with("User@qq.com")


def test_http_budget_and_challenge_stop_before_delivery(snapshot: Path) -> None:
    redis = fakeredis.FakeServer()
    limiter = RedisEmailCodeLimiter(
        fakeredis.FakeRedis(server=redis), b"a" * 32, EmailCodeLimits(2, 1, 60)
    )
    verifier = Mock(side_effect=HumanCheckError("HUMAN_CHECK_FAILED", 403))
    sender = Mock()
    endpoint = EmailCodeEndpoint(ORIGIN, limiter.reserve, verifier, sender)
    with TestClient(
        create_app(snapshot, email_code_endpoint=endpoint), client=("192.0.2.10", 50123)
    ) as browser:
        denied = browser.post(PATH, headers=HEADERS, json=DATA)
        assert (
            denied.status_code == 403 and denied.json()["code"] == "HUMAN_CHECK_FAILED"
        )
        limited = browser.post(PATH, headers=HEADERS, json=DATA)
        assert (
            limited.status_code == 429 and 0 < int(limited.headers["Retry-After"]) <= 60
        )
        redis.connected = False
        unavailable = browser.post(
            PATH, headers=HEADERS, json={**DATA, "email": "other@qq.com"}
        )
        assert (
            unavailable.status_code == 503
            and unavailable.json()["code"] == "REDIS_UNAVAILABLE"
        )
    assert verifier.call_count == 1
    sender.assert_not_called()


def test_distributed_quota_has_no_parallel_overrun() -> None:
    client = fakeredis.FakeRedis()
    limiter = RedisEmailCodeLimiter(client, b"a" * 32)
    barrier = Barrier(8, timeout=5)

    def reserve() -> int:
        barrier.wait()
        return limiter.reserve("192.0.2.10", "same@qq.com")

    with ThreadPoolExecutor(max_workers=8) as execution:
        requests = [execution.submit(reserve) for _ in range(8)]
        results = [request.result(timeout=7) for request in requests]
    assert results.count(0) == 3
    assert all(b"same@qq.com" not in key for key in client.scan_iter())
    assert limiter.reserve("192.0.2.10", "second@qq.com") == 0
    assert limiter.reserve("192.0.2.10", "third@qq.com") == 0
    assert limiter.reserve("192.0.2.10", "fourth@qq.com") > 0


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({}, None),
        ({"hostname": "elsewhere.test"}, "HUMAN_CHECK_FAILED"),
        ({"action": "other"}, "HUMAN_CHECK_FAILED"),
        (
            {"success": False, "error-codes": ["internal-error"]},
            "HUMAN_CHECK_UNAVAILABLE",
        ),
        ({"challenge_ts": "2020-01-01T00:00:00Z"}, "HUMAN_CHECK_FAILED"),
    ],
)
def test_turnstile_validates_upstream_response(
    override: dict, expected: str | None
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == SITEVERIFY_URL
        assert parse_qs(request.content.decode()) == {
            "secret": ["test-secret"],
            "response": ["token"],
            "remoteip": ["192.0.2.10"],
        }
        content = {
            "success": True,
            "hostname": "music.example.test",
            "action": "account_auth",
            "challenge_ts": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
            **override,
        }
        return httpx2.Response(
            200, stream=httpx2.ByteStream(json.dumps(content).encode())
        )

    with httpx2.Client(transport=httpx2.MockTransport(respond)) as client:
        verifier = TurnstileVerifier(client, "test-secret", "music.example.test")
        if expected is None:
            verifier.verify("token", "192.0.2.10")
        else:
            with pytest.raises(HumanCheckError, match=expected):
                verifier.verify("token", "192.0.2.10")


@pytest.mark.parametrize("oversized", [True, False])
def test_turnstile_rejects_oversized_responses_and_redirects(oversized: bool) -> None:
    requests = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(str(request.url))
        if oversized:
            return httpx2.Response(200, stream=httpx2.ByteStream(b"x" * 16385))
        return httpx2.Response(302, headers={"Location": "https://other.example.test"})

    with httpx2.Client(
        transport=httpx2.MockTransport(respond), follow_redirects=True
    ) as client:
        verifier = TurnstileVerifier(client, "test-secret", "music.example.test")
        with pytest.raises(HumanCheckError, match="^HUMAN_CHECK_UNAVAILABLE$"):
            verifier.verify("token", "192.0.2.10")
    assert requests == [SITEVERIFY_URL]


def test_turnstile_explicit_test_mode_accepts_official_passing_key():
    def respond(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            stream=httpx2.ByteStream(
                json.dumps(
                    {
                        "success": True,
                        "hostname": "example.com",
                        "challenge_ts": datetime.now(UTC).isoformat(),
                    }
                ).encode()
            ),
        )

    with httpx2.Client(transport=httpx2.MockTransport(respond)) as client:
        TurnstileVerifier(
            client,
            "1x0000000000000000000000000000000AA",
            "music.example.test",
            allow_test_keys=True,
        ).verify("XXXX.DUMMY.TOKEN.XXXX", "192.0.2.10")
