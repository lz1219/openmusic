import asyncio
import json
from dataclasses import dataclass, field
from hmac import digest

import httpx2

from wanwan.infrastructure.providers.meting_signing import meting_authorization

_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class MetingCatalogUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class MetingCatalogSettings:
    base_url: str
    token: str = field(repr=False)

    def configuration_proof(self, gateway_secret: str) -> str:
        return digest(
            gateway_secret.encode(), f"{self.base_url}\n{self.token}".encode(), "sha256"
        ).hex()


class PublicMetingCatalog:
    def __init__(
        self, settings: MetingCatalogSettings, client: httpx2.AsyncClient
    ) -> None:
        self._settings = settings
        self._client = client

    async def search(self, parameters: dict[str, str], account_id: str = "") -> bytes:
        body = await self._read("search", parameters, account_id)
        try:
            rows = json.loads(body.decode("utf-8"), parse_constant=_invalid_constant)
        except (ValueError, RecursionError) as error:
            raise MetingCatalogUnavailable("Meting returned invalid JSON") from error
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise MetingCatalogUnavailable("Meting search did not return a song array")
        return body

    async def lyrics(self, parameters: dict[str, str], account_id: str = "") -> str:
        body = await self._read("lrc", parameters, account_id)
        return body.decode("utf-8", errors="replace")

    async def playback(
        self, parameters: dict[str, str], account_id: str = ""
    ) -> tuple[str, str]:
        body = await self._read("url", parameters, account_id)
        return body.decode("utf-8", errors="replace"), httpx2.URL(
            self._settings.base_url
        ).host

    async def _read(
        self, operation: str, parameters: dict[str, str], account_id: str
    ) -> bytes:
        request = httpx2.Request(
            "GET",
            f"{self._settings.base_url}/api",
            params={"server": "netease", "type": operation, **parameters},
        )
        request.headers.update(
            meting_authorization(request, self._settings.token, account_id)
        )
        try:
            async with asyncio.timeout(8):
                response = await self._client.send(
                    request, stream=True, follow_redirects=False
                )
                try:
                    if operation == "url" and response.status_code in {
                        301,
                        302,
                        303,
                        307,
                        308,
                    }:
                        return response.headers.get("location", "").encode()
                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        body.extend(chunk)
                        if len(body) > _MAX_RESPONSE_BYTES:
                            raise MetingCatalogUnavailable(
                                "Meting response exceeds the size limit"
                            )
                finally:
                    await response.aclose()
        except (httpx2.HTTPError, TimeoutError) as error:
            raise MetingCatalogUnavailable("Meting catalog is unavailable") from error
        return bytes(body)


def _invalid_constant(_value: str) -> None:
    raise ValueError("Invalid JSON constant")
