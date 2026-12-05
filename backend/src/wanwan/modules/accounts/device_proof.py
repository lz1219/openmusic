import base64
import json
import re
from dataclasses import dataclass
from hashlib import sha256

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

_CLOCK_WINDOW_MS = 60_000
_MAX_JS_INTEGER = 2**53 - 1


class DeviceProofError(RuntimeError):
    def __init__(self, code: str = "ACCOUNT_DEVICE_PROOF_REQUIRED") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class DevicePublicKey:
    x: str
    y: str

    @property
    def key_id(self) -> str:
        value = json.dumps(
            {"kty": "EC", "crv": "P-256", "x": self.x, "y": self.y},
            separators=(",", ":"),
        )
        return sha256(value.encode("ascii")).hexdigest()

    def to_crypto_key(self) -> ec.EllipticCurvePublicKey:
        return ec.EllipticCurvePublicNumbers(
            int.from_bytes(_decode(self.x, 32), "big"),
            int.from_bytes(_decode(self.y, 32), "big"),
            ec.SECP256R1(),
        ).public_key()

    @classmethod
    def from_jwk(cls, value: object) -> "DevicePublicKey":
        if (
            not isinstance(value, dict)
            or value.get("kty") != "EC"
            or value.get("crv") != "P-256"
            or "d" in value
        ):
            raise DeviceProofError()
        x, y = value.get("x"), value.get("y")
        if (
            not isinstance(x, str)
            or not isinstance(y, str)
            or len(x) != 43
            or len(y) != 43
        ):
            raise DeviceProofError()
        return cls(x, y)


@dataclass(frozen=True)
class VerifiedDeviceProof:
    key: DevicePublicKey
    nonce: str
    timestamp_ms: int


def verify_device_proof(
    encoded: str,
    *,
    method: str,
    request_target: str,
    body: bytes,
    session_id: str,
    now_ms: int,
    expected_key: DevicePublicKey | None = None,
) -> VerifiedDeviceProof:
    if not 1 <= len(encoded) <= 2048 or (
        expected_key is None and session_id != "login"
    ):
        raise DeviceProofError()

    try:
        proof = json.loads(_decode(encoded))
        if (
            not isinstance(proof, dict)
            or type(proof.get("v")) is not int
            or proof["v"] != 1
            or proof.get("sid") != session_id
        ):
            raise DeviceProofError()
        timestamp, nonce, signature = (
            proof.get("ts"),
            proof.get("nonce"),
            proof.get("sig"),
        )
        if type(timestamp) is not int or abs(timestamp) > _MAX_JS_INTEGER:
            raise DeviceProofError()
        if (
            not isinstance(nonce, str)
            or not isinstance(signature, str)
            or len(nonce) != 32
            or len(signature) != 86
        ):
            raise DeviceProofError()
        _decode(nonce, 24)
        raw_signature = _decode(signature, 64)
        skewed = abs(now_ms - timestamp) > _CLOCK_WINDOW_MS
        if skewed and session_id != "login":
            raise DeviceProofError()

        key = (
            expected_key
            if expected_key is not None
            else DevicePublicKey.from_jwk(proof.get("key"))
        )
        body_digest = _encode(sha256(body).digest())
        message = "\n".join(
            (
                "openmusic-device-v1",
                session_id,
                method.upper(),
                request_target,
                body_digest,
                str(timestamp),
                nonce,
            )
        ).encode("utf-8")
        der_signature = utils.encode_dss_signature(
            int.from_bytes(raw_signature[:32], "big"),
            int.from_bytes(raw_signature[32:], "big"),
        )
        key.to_crypto_key().verify(der_signature, message, ec.ECDSA(hashes.SHA256()))
    except (ValueError, InvalidSignature):
        raise DeviceProofError() from None

    if skewed:
        raise DeviceProofError("ACCOUNT_DEVICE_CLOCK_SKEW")
    return VerifiedDeviceProof(key, nonce, timestamp)


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value: str, length: int | None = None) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise DeviceProofError()
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if _encode(raw) != value or (length is not None and len(raw) != length):
        raise DeviceProofError()
    return raw
