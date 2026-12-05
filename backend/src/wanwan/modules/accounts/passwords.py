from hashlib import scrypt
from hmac import compare_digest
from secrets import token_hex
from threading import BoundedSemaphore

from pydantic import BaseModel, ConfigDict, Field

_verification_slots = BoundedSemaphore(2)


class PasswordVerificationBusy(RuntimeError):
    pass


class LegacyPassword(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    salt: str = Field(pattern=r"^[0-9a-f]{32}$")
    hash: str = Field(pattern=r"^[0-9a-f]{128}$")


def password_length_valid(password: str, minimum: int = 1) -> bool:
    if len(password) > 128:
        return False
    units = len(password.encode("utf-16-le", errors="surrogatepass")) // 2
    return minimum <= units <= 128


def create_email_password(password: str) -> LegacyPassword:
    if not password_length_valid(password, minimum=8):
        raise ValueError("Password length is invalid")
    salt = token_hex(16)
    return LegacyPassword(salt=salt, hash=_derive(password, salt))


def verify_legacy_password(password: str, record: LegacyPassword) -> bool:
    if not password_length_valid(password):
        return False
    return compare_digest(_derive(password, record.salt), record.hash)


def _derive(password: str, salt: str) -> str:
    if not _verification_slots.acquire(blocking=False):
        raise PasswordVerificationBusy("Password verification capacity reached")
    try:
        # Node encodes lone UTF-16 surrogates as the UTF-8 replacement character.
        utf16 = password.encode("utf-16-le", errors="surrogatepass")
        password_bytes = utf16.decode("utf-16-le", errors="replace").encode("utf-8")
        digest = scrypt(
            password_bytes,
            salt=salt.encode("ascii"),
            n=32768,
            r=8,
            p=1,
            maxmem=64 * 1024 * 1024,
            dklen=64,
        )
        return digest.hex()
    finally:
        _verification_slots.release()
