import json
from datetime import UTC, datetime, timedelta
from threading import BoundedSemaphore
from time import monotonic

import httpx2

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_PASSING_TEST_SECRET = "1x0000000000000000000000000000000AA"


class HumanCheckError(RuntimeError):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class TurnstileVerifier:
    def __init__(
        self,
        client: httpx2.Client,
        secret: str,
        hostname: str,
        *,
        allow_test_keys: bool = False,
    ) -> None:
        self._client = client
        self._secret = secret
        self._hostname = hostname.lower()
        self._allow_test_keys = allow_test_keys
        self._slots = BoundedSemaphore(4)

    def verify(self, token: str, source: str) -> None:
        if not token.strip() or len(token) > 2048:
            raise HumanCheckError("HUMAN_CHECK_REQUIRED", 400)
        if not self._slots.acquire(blocking=False):
            raise HumanCheckError("HUMAN_CHECK_UNAVAILABLE", 503)
        try:
            result = self._request(token, source)
        except (httpx2.HTTPError, TypeError, ValueError):
            raise HumanCheckError("HUMAN_CHECK_UNAVAILABLE", 503) from None
        finally:
            self._slots.release()

        errors = result.get("error-codes")
        if isinstance(errors, list) and "internal-error" in errors:
            raise HumanCheckError("HUMAN_CHECK_UNAVAILABLE", 503)
        if (
            self._allow_test_keys
            and self._secret == _PASSING_TEST_SECRET
            and result.get("success") is True
        ):
            return
        if (
            result.get("success") is not True
            or str(result.get("hostname", "")).lower() != self._hostname
            or result.get("action") != "account_auth"
            or not self._fresh(result.get("challenge_ts"))
        ):
            raise HumanCheckError("HUMAN_CHECK_FAILED", 403)

    def _request(self, token: str, source: str) -> dict:
        payload = {"secret": self._secret, "response": token, "remoteip": source}
        deadline = monotonic() + 6.5
        with self._client.stream(
            "POST",
            SITEVERIFY_URL,
            data=payload,
            headers={"Accept-Encoding": "identity"},
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_raw():
                if len(body) + len(chunk) > 16384 or monotonic() > deadline:
                    raise ValueError("Invalid challenge response size")
                body.extend(chunk)
        result = json.loads(body)
        if not isinstance(result, dict):
            raise TypeError("Invalid challenge response format")
        return result

    @staticmethod
    def _fresh(value: object) -> bool:
        if not isinstance(value, str):
            return False
        try:
            timestamp = datetime.fromisoformat(value)
        except ValueError:
            return False
        if timestamp.tzinfo is None:
            return False
        age = datetime.now(UTC) - timestamp
        return timedelta(seconds=-30) <= age <= timedelta(minutes=5)
