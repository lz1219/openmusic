import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx2
from psycopg_pool import ConnectionPool
from redis import Redis

from wanwan.infrastructure.providers.smtp import SmtpSender, SmtpSettings
from wanwan.infrastructure.providers.turnstile import TurnstileVerifier
from wanwan.modules.accounts.email_auth import EmailAuthService
from wanwan.modules.accounts.email_code_api import EmailCodeEndpoint
from wanwan.modules.accounts.email_code_limits import RedisEmailCodeLimiter
from wanwan.modules.accounts.email_repository import PostgresEmailAccounts
from wanwan.modules.accounts.email_verification import EmailVerificationService
from wanwan.modules.accounts.github_oauth import (
    GitHubOAuthEndpoint,
    GitHubOAuthSettings,
    PostgresGitHubAccounts,
)
from wanwan.modules.accounts.session_api import AccountSessionEndpoint
from wanwan.modules.accounts.sessions import RedisAccountSessions
from wanwan.modules.accounts.verification_repository import RedisVerificationStore


@dataclass(frozen=True)
class EmailCodeSettings:
    origin: str
    redis_url: str = field(repr=False)
    verification_secret: bytes = field(repr=False)
    turnstile_secret: str = field(repr=False)
    smtp: SmtpSettings
    session_site_key: str | None = None
    github: GitHubOAuthSettings | None = None

    @classmethod
    def from_environment(cls) -> "EmailCodeSettings | None":
        if os.environ.get("WANWAN_EMAIL_CODE_ENABLED") != "1":
            return None
        origin = required("WANWAN_AUTH_ORIGIN").rstrip("/")
        url = urlsplit(origin)
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not url.hostname
            or url.path
            or url.query
            or url.fragment
            or url.username
            or url.password
            or (url.scheme != "https" and not (url.scheme == "http" and local))
        ):
            raise ValueError(
                "WANWAN_AUTH_ORIGIN must be an exact HTTPS origin or loopback HTTP origin"
            )
        github_client_id = os.environ.get("WANWAN_GITHUB_CLIENT_ID", "").strip()
        github_client_secret = os.environ.get("WANWAN_GITHUB_CLIENT_SECRET", "").strip()
        if bool(github_client_id) != bool(github_client_secret):
            raise ValueError("GitHub OAuth requires both client ID and client secret")
        github = (
            GitHubOAuthSettings(
                origin,
                github_client_id,
                github_client_secret,
                f"{origin}/api/auth/github/callback",
                os.environ.get("WANWAN_GITHUB_SCOPE", "read:user").strip(),
            )
            if github_client_id
            else None
        )
        smtp_mode = os.environ.get("WANWAN_SMTP_MODE", "ssl")
        session_site_key = (
            required("WANWAN_TURNSTILE_SITE_KEY")
            if os.environ.get("WANWAN_DEVICE_SESSIONS_ENABLED") == "1"
            else None
        )
        if github is not None and session_site_key is None:
            raise ValueError("GitHub OAuth requires device sessions")
        if smtp_mode not in {"ssl", "starttls"}:
            raise ValueError("WANWAN_SMTP_MODE must be ssl or starttls")
        return cls(
            origin=origin,
            redis_url=required("WANWAN_AUTH_REDIS_URL"),
            verification_secret=required("WANWAN_EMAIL_VERIFICATION_SECRET").encode(),
            turnstile_secret=required("WANWAN_TURNSTILE_SECRET"),
            session_site_key=session_site_key,
            github=github,
            smtp=SmtpSettings(
                host=required("WANWAN_SMTP_HOST"),
                port=int(
                    os.environ.get(
                        "WANWAN_SMTP_PORT", "465" if smtp_mode == "ssl" else "587"
                    )
                ),
                sender=required("WANWAN_SMTP_SENDER"),
                mode=smtp_mode,
                username=os.environ.get("WANWAN_SMTP_USERNAME", ""),
                password=os.environ.get("WANWAN_SMTP_PASSWORD", ""),
            ),
        )


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"{name} is required when email codes are enabled")
    return value


@contextmanager
def create_account_endpoints(
    settings: EmailCodeSettings, pool: ConnectionPool
) -> Iterator[
    tuple[
        EmailCodeEndpoint,
        AccountSessionEndpoint | None,
        RedisEmailCodeLimiter,
        Redis,
        GitHubOAuthEndpoint | None,
    ]
]:
    with (
        Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=3,
            socket_timeout=3,
            max_connections=8,
        ) as redis,
        httpx2.Client(
            timeout=5,
            trust_env=False,
            limits=httpx2.Limits(max_connections=4, max_keepalive_connections=4),
        ) as http_client,
    ):
        mailer = SmtpSender(settings.smtp)
        verification = EmailVerificationService(
            RedisVerificationStore(redis),
            settings.verification_secret,
            mailer.send_text,
        )
        repository = PostgresEmailAccounts(pool)
        accounts = EmailAuthService(repository, verification)
        limiter = RedisEmailCodeLimiter(redis, settings.verification_secret)
        challenge = TurnstileVerifier(
            http_client,
            settings.turnstile_secret,
            urlsplit(settings.origin).hostname or "",
            allow_test_keys=os.environ.get("WANWAN_TURNSTILE_TEST_MODE") == "1",
        )
        code = EmailCodeEndpoint(
            settings.origin, limiter.reserve, challenge.verify, accounts.request_code
        )
        sessions = None
        github = None
        if settings.session_site_key is not None:
            repository.require_session_schema()
            sessions = AccountSessionEndpoint(
                settings.origin,
                settings.session_site_key,
                accounts,
                RedisAccountSessions(redis),
                repository.find_profile,
                limiter.reserve_account,
                challenge.verify,
                settings.github is not None,
                repository.update_nickname,
            )
            if settings.github is not None:
                github = GitHubOAuthEndpoint(
                    settings.github,
                    settings.verification_secret,
                    PostgresGitHubAccounts(pool),
                    sessions.sessions,
                    redis,
                    http_client,
                    limiter.reserve_oauth,
                )
        yield code, sessions, limiter, redis, github
