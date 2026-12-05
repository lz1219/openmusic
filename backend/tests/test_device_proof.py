import base64
import json
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

from wanwan.modules.accounts.device_proof import (
    DeviceProofError,
    DevicePublicKey,
    verify_device_proof,
)

NOW = 1_800_000_000_000
TARGET = "/api/auth/email/login?mode=password"
BODY = '{"email":"user@qq.com","password":"本地测试"}'.encode()


def encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def signed_proof(
    private_key: ec.EllipticCurvePrivateKey, sid: str = "login", timestamp: int = NOW
) -> tuple[str, DevicePublicKey]:
    point = private_key.public_key().public_numbers()
    public_key = DevicePublicKey(
        encode(point.x.to_bytes(32, "big")), encode(point.y.to_bytes(32, "big"))
    )
    nonce = encode(b"n" * 24)
    message = "\n".join(
        (
            "openmusic-device-v1",
            sid,
            "POST",
            TARGET,
            encode(sha256(BODY).digest()),
            str(timestamp),
            nonce,
        )
    )
    r, s = utils.decode_dss_signature(
        private_key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))
    )
    proof = {
        "v": 1,
        "sid": sid,
        "ts": timestamp,
        "nonce": nonce,
        "sig": encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")),
        "key": {"kty": "EC", "crv": "P-256", "x": public_key.x, "y": public_key.y},
    }
    return encode(json.dumps(proof).encode()), public_key


def test_login_proof_binds_the_signed_request_to_the_key() -> None:
    proof, public_key = signed_proof(ec.generate_private_key(ec.SECP256R1()))
    inputs = {
        "method": "post",
        "request_target": TARGET,
        "body": BODY,
        "session_id": "login",
        "now_ms": NOW,
    }
    assert verify_device_proof(proof, **inputs).key == public_key
    for altered in (
        {"body": BODY + b" "},
        {"request_target": TARGET + "&extra=1"},
        {"method": "GET"},
    ):
        with pytest.raises(DeviceProofError, match="^ACCOUNT_DEVICE_PROOF_REQUIRED$"):
            verify_device_proof(proof, **(inputs | altered))


def test_session_proof_requires_the_separately_bound_key() -> None:
    proof, public_key = signed_proof(
        ec.generate_private_key(ec.SECP256R1()), sid="bound-session"
    )
    other_key = signed_proof(ec.generate_private_key(ec.SECP256R1()))[1]
    inputs = {
        "method": "POST",
        "request_target": TARGET,
        "body": BODY,
        "session_id": "bound-session",
        "now_ms": NOW,
    }
    assert (
        verify_device_proof(proof, **inputs, expected_key=public_key).key == public_key
    )
    for missing_or_wrong in (None, other_key):
        with pytest.raises(DeviceProofError, match="^ACCOUNT_DEVICE_PROOF_REQUIRED$"):
            verify_device_proof(proof, **inputs, expected_key=missing_or_wrong)


def test_clock_skew_is_only_reported_for_a_valid_login_signature() -> None:
    proof, _ = signed_proof(
        ec.generate_private_key(ec.SECP256R1()), timestamp=NOW - 60001
    )
    inputs = {
        "method": "POST",
        "request_target": TARGET,
        "body": BODY,
        "session_id": "login",
        "now_ms": NOW,
    }
    with pytest.raises(DeviceProofError, match="^ACCOUNT_DEVICE_CLOCK_SKEW$"):
        verify_device_proof(proof, **inputs)
    with pytest.raises(DeviceProofError, match="^ACCOUNT_DEVICE_PROOF_REQUIRED$"):
        verify_device_proof(proof, **(inputs | {"body": b"changed"}))
