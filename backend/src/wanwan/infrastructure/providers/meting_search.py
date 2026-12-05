import asyncio
import json
from base64 import urlsafe_b64encode
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import digest
from secrets import token_urlsafe
from time import time

import httpx2

_EMPTY_BODY_HASH = sha256(b"").hexdigest()
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class MetingSearchUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class MetingSearchSettings:
    base_url: str
    token: str = field(repr=False)

    def configuration_proof(self, gateway_secret: str) -> str:
        return digest(
            gateway_secret.encode(), f"{self.base_url}\n{self.token}".encode(), "sha256"
        ).hex()


class PublicMetingSearch:
    def __init__(
        self, settings: MetingSearchSettings, client: httpx2.AsyncClient
    ) -> None:
        self._settings = settings
        self._client = client

    async def search(self, parameters: dict[str, str], account_id: str = "") -> bytes:
        request = httpx2.Request(
            "GET",
            f"{self._settings.base_url}/api",
            params={"server": "netease", "type": "search", **parameters},
        )
        request.headers.update(
            _authorization(request, self._settings.token, account_id)
        )
        try:
            async with asyncio.timeout(8):
                response = await self._client.send(
                    request, stream=True, follow_redirects=False
                )
                try:
                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        body.extend(chunk)
                        if len(body) > _MAX_RESPONSE_BYTES:
                            raise MetingSearchUnavailable(
                                "Meting response exceeds the size limit"
                            )
                finally:
                    await response.aclose()
            rows = json.loads(body.decode("utf-8"), parse_constant=_invalid_constant)
        except (httpx2.HTTPError, ValueError, TimeoutError, RecursionError) as error:
            raise MetingSearchUnavailable("Meting search is unavailable") from error
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise MetingSearchUnavailable("Meting search did not return a song array")
        return bytes(body)


def _invalid_constant(_value: str) -> None:
    raise ValueError("Invalid JSON constant")


def _authorization(
    request: httpx2.Request, token: str, account_id: str
) -> dict[str, str]:
    url = request.url
    origin = str(url.copy_with(path="/", query=None, fragment=None)).removesuffix("/")
    claims = {
        "v": 1,
        "aud": origin,
        "sub": account_id or "openmusic:system",
        "purpose": "account" if account_id else "system",
        "ts": int(time()),
        "nonce": token_urlsafe(18),
    }
    encoded = _base64(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = b"\n".join(
        (encoded.encode(), b"GET", url.raw_path, _EMPTY_BODY_HASH.encode())
    )
    return {
        "Authorization": f"Bearer {token}",
        "X-OpenMusic-Assertion": encoded,
        "X-OpenMusic-Signature": _base64(
            digest(token.encode(), signing_input, "sha256")
        ),
    }


def _base64(value: bytes) -> str:
    return urlsafe_b64encode(value).decode().rstrip("=")
