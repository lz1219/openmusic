import os
import re
from dataclasses import dataclass, field
from getpass import getpass
from hashlib import sha256
from urllib.parse import urlsplit

from wanwan.modules.accounts.passwords import LegacyPassword, create_email_password

_ACCOUNT = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
ADMIN_ENTRY_PATH = re.compile(r"/[A-Za-z0-9_-]{12,64}")


@dataclass(frozen=True)
class AdminSettings:
    origin: str
    redis_url: str = field(repr=False)
    username: str
    password: LegacyPassword = field(repr=False)
    entry_path: str = field(default="", repr=False)

    @classmethod
    def from_environment(cls) -> "AdminSettings | None":
        if os.environ.get("WANWAN_ADMIN_ENABLED") != "1":
            return None
        origin = os.environ.get("WANWAN_AUTH_ORIGIN", "").rstrip("/")
        parsed = urlsplit(origin)
        if (
            not parsed.hostname
            or parsed.netloc != parsed.netloc.lower()
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
            or not (
                parsed.scheme == "https"
                or (
                    parsed.scheme == "http"
                    and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                )
            )
        ):
            raise ValueError("Admin requires an exact HTTPS or loopback HTTP origin")
        redis_url = os.environ.get("WANWAN_AUTH_REDIS_URL", "")
        username = os.environ.get("WANWAN_ADMIN_USERNAME", "")
        salt, separator, digest = os.environ.get(
            "WANWAN_ADMIN_PASSWORD_SCRYPT", ""
        ).partition(":")
        if not redis_url or not _ACCOUNT.fullmatch(username) or not separator:
            raise ValueError("Admin requires Redis and a valid configured credential")
        entry_path = os.environ.get("WANWAN_ADMIN_ENTRY_PATH", "")
        if entry_path and not ADMIN_ENTRY_PATH.fullmatch(entry_path):
            raise ValueError(
                "Admin entry path must contain a single 12–64 character segment"
            )
        return cls(
            origin,
            redis_url,
            username,
            LegacyPassword(salt=salt, hash=digest),
            entry_path,
        )

    def credential_version(self) -> str:
        return sha256(
            f"{self.username}\n{self.password.salt}\n{self.password.hash}".encode()
        ).hexdigest()


def main() -> None:
    password = getpass("管理员密码（至少 12 位）：")
    if len(password) < 12 or password != getpass("再次输入密码："):
        raise SystemExit("密码太短或两次输入不一致")
    try:
        record = create_email_password(password)
    except ValueError:
        raise SystemExit("密码长度无效") from None
    print(f"{record.salt}:{record.hash}")


if __name__ == "__main__":
    main()
