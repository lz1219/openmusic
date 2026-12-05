import asyncio
import json
import re
from dataclasses import dataclass, field

import httpx2

from wanwan.infrastructure.providers.meting_signing import meting_authorization

_REVOCATION_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")
_ABSENT_CONTRIBUTION = "找不到对应的共享记录，可能已经取消"
_PLATFORMS = frozenset({"netease", "tencent", "kugou", "qishui"})
_MAX_BODY = 128 * 1024


class ContributionRejected(RuntimeError):
    """The remote response says the contribution request was rejected."""


class ContributionUnconfirmed(RuntimeError):
    """The remote store may already have accepted the operation."""


@dataclass(frozen=True)
class MetingContribution:
    platform: str
    provider_name: str
    cookie: str = field(repr=False)
    revoke_token: str = field(repr=False)


class MetingMemberships:
    def __init__(self, base_url: str, token: str, client: httpx2.AsyncClient) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._client = client

    async def contribute(
        self, account_id: str, contribution: MetingContribution
    ) -> str:
        _require_revoke_token(contribution.revoke_token)
        if contribution.platform not in _PLATFORMS or not contribution.cookie.strip():
            raise ContributionRejected("Invalid contribution platform or credential")
        status, payload = await self._send(
            account_id,
            "/admin/contribute",
            {
                "platform": contribution.platform,
                "cookie": contribution.cookie,
                "providerName": contribution.provider_name,
                "revokeToken": contribution.revoke_token,
            },
            timeout=45,
        )
        _expect_success(status, payload)
        data = payload.get("data")
        cookie_id = data.get("id") if isinstance(data, dict) else None
        if (
            payload.get("revokeToken") != contribution.revoke_token
            or not isinstance(cookie_id, str)
            or not 0 < len(cookie_id) <= 256
        ):
            raise ContributionUnconfirmed(
                "Meting did not confirm the contribution reference"
            )
        return cookie_id

    async def revoke(self, account_id: str, revoke_token: str) -> None:
        _require_revoke_token(revoke_token)
        status, payload = await self._send(
            account_id,
            "/admin/contributions/revoke",
            {"revokeToken": revoke_token},
            timeout=20,
        )
        if (
            status == 404
            and payload.get("success") is False
            and payload.get("error") == _ABSENT_CONTRIBUTION
        ):
            return
        if status == 404:
            raise ContributionUnconfirmed(
                "Meting did not confirm the revoked reference"
            )
        _expect_success(status, payload)

    async def _send(
        self, account_id: str, path: str, payload: dict, *, timeout: float
    ) -> tuple[int, dict]:
        request = httpx2.Request("POST", f"{self._base_url}{path}", json=payload)
        request.headers.update(meting_authorization(request, self._token, account_id))
        try:
            async with asyncio.timeout(timeout):
                response = await self._client.send(
                    request, stream=True, follow_redirects=False
                )
                try:
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        body.extend(chunk)
                        if len(body) > _MAX_BODY:
                            raise ContributionUnconfirmed(
                                "Meting contribution response is too large"
                            )
                finally:
                    await response.aclose()
            data = json.loads(body)
        except (httpx2.HTTPError, TimeoutError, ValueError, RecursionError):
            raise ContributionUnconfirmed(
                "Meting contribution outcome is unknown"
            ) from None
        if not isinstance(data, dict):
            raise ContributionUnconfirmed("Meting contribution response is invalid")
        return response.status_code, data


def _require_revoke_token(value: str) -> None:
    if not _REVOCATION_TOKEN.fullmatch(value):
        raise ContributionRejected("Invalid contribution revocation reference")


def _expect_success(status: int, payload: dict) -> None:
    if 200 <= status < 300 and payload.get("success") is True:
        return
    if 400 <= status < 500 and payload.get("success") is False:
        raise ContributionRejected("Meting rejected the contribution operation")
    raise ContributionUnconfirmed("Meting contribution was not confirmed")
