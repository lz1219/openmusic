import json
import re
from base64 import b64decode
from dataclasses import dataclass, field
from secrets import token_bytes

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from wanwan.modules.memberships.models import Credential, MembershipError, Platform


def decode_key(value: str) -> bytes:
    value = value.strip()
    try:
        key = (
            bytes.fromhex(value)
            if re.fullmatch(r"[a-fA-F0-9]{64}", value)
            else _decode_base64(value)
        )
    except ValueError:
        raise MembershipError("Invalid membership encryption key") from None
    if len(key) != 32:
        raise MembershipError("Membership encryption key must contain 32 bytes")
    return key


def open_legacy_cookie(
    stored: str, account_id: str, platform: Platform, keys: tuple[bytes, ...]
) -> str:
    if not stored.startswith("enc:v1:"):
        raise MembershipError("Legacy credential is not encrypted")
    try:
        payload = _decode_base64(stored.removeprefix("enc:v1:"))
    except ValueError:
        raise MembershipError("Invalid legacy credential envelope") from None
    if len(payload) < 29:
        raise MembershipError("Invalid legacy credential envelope")
    aad = f"openmusic:sensitive:account-music:{account_id}:{platform}".encode()
    for key in keys:
        try:
            cookie = (
                AESGCM(key)
                .decrypt(payload[:12], payload[28:] + payload[12:28], aad)
                .decode()
            )
        except (InvalidTag, UnicodeDecodeError):
            continue
        if cookie.strip():
            return cookie
    raise MembershipError("Legacy credential cannot be authenticated")


@dataclass(frozen=True)
class CredentialBox:
    key_id: str
    key: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.key_id) or len(self.key) != 32:
            raise MembershipError("Invalid candidate key or key ID")

    def seal(
        self, credential: Credential, account_id: str, platform: Platform
    ) -> bytes:
        nonce = token_bytes(12)
        payload = json.dumps(
            [credential.cookie, credential.revoke_token], ensure_ascii=True
        ).encode()
        envelope = (
            b"\x01"
            + nonce
            + AESGCM(self.key).encrypt(nonce, payload, self._aad(account_id, platform))
        )
        if len(envelope) > 65536:
            raise MembershipError(
                "Candidate credential envelope exceeds the size limit"
            )
        return envelope

    def open(
        self, envelope: bytes, key_id: str, account_id: str, platform: Platform
    ) -> Credential:
        if (
            key_id != self.key_id
            or not envelope.startswith(b"\x01")
            or len(envelope) < 30
        ):
            raise MembershipError(
                "Candidate credential version or key ID does not match"
            )
        try:
            decoded = json.loads(
                AESGCM(self.key).decrypt(
                    envelope[1:13], envelope[13:], self._aad(account_id, platform)
                )
            )
        except (InvalidTag, ValueError, RecursionError):
            raise MembershipError(
                "Candidate credential cannot be authenticated"
            ) from None
        if (
            not isinstance(decoded, list)
            or len(decoded) != 2
            or not all(isinstance(value, str) for value in decoded)
            or not decoded[0]
        ):
            raise MembershipError("Candidate credential is invalid")
        return Credential(*decoded)

    def _aad(self, account_id: str, platform: Platform) -> bytes:
        return (
            f"wanwan:music-membership:v1:{account_id}:{platform}:{self.key_id}".encode()
        )


def _decode_base64(value: str) -> bytes:
    return b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
