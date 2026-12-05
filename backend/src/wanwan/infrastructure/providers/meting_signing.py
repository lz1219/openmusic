import json
from base64 import urlsafe_b64encode
from hashlib import sha256
from hmac import digest
from secrets import token_urlsafe
from time import time

import httpx2


def meting_authorization(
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
        (
            encoded.encode(),
            request.method.upper().encode(),
            url.raw_path,
            sha256(request.content).hexdigest().encode(),
        )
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
