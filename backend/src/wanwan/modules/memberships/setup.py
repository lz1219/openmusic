import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx2
from psycopg_pool import ConnectionPool

from wanwan.infrastructure.providers.meting_memberships import MetingMemberships
from wanwan.modules.memberships.credentials import CredentialBox, decode_key
from wanwan.modules.memberships.operations import MembershipOperations
from wanwan.modules.memberships.service import MembershipMutations


@dataclass(frozen=True)
class MembershipWriteSettings:
    base: str
    token: str = field(repr=False)
    box: CredentialBox = field(repr=False)
    sharing_enabled: bool

    @classmethod
    def from_environment(cls) -> "MembershipWriteSettings | None":
        if os.environ.get("WANWAN_MEMBERSHIP_WRITER_ENABLED") != "1":
            return None
        base = (
            os.environ.get("WANWAN_MEMBERSHIP_METING_BASE_URL", "").strip().rstrip("/")
        )
        token = os.environ.get("WANWAN_MEMBERSHIP_METING_TOKEN", "").strip()
        url = urlsplit(base)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.query
            or url.fragment
            or url.username is not None
            or url.password is not None
            or not token
            or not all(0x21 <= ord(char) <= 0x7E for char in token)
        ):
            raise ValueError("Invalid membership Meting URL or token")
        box = CredentialBox(
            os.environ.get("WANWAN_MEMBERSHIP_KEY_ID", ""),
            decode_key(os.environ.get("WANWAN_MEMBERSHIP_KEY", "")),
        )
        return cls(
            base, token, box, os.environ.get("WANWAN_MEMBERSHIP_SHARING_ENABLED") == "1"
        )


@asynccontextmanager
async def open_membership_writer(
    pool: ConnectionPool, settings: MembershipWriteSettings
) -> AsyncIterator[MembershipMutations]:
    async with httpx2.AsyncClient(
        trust_env=False, limits=httpx2.Limits(max_connections=4), timeout=45
    ) as client:
        yield MembershipMutations(
            MembershipOperations(pool, settings.box),
            MetingMemberships(settings.base, settings.token, client),
            settings.sharing_enabled,
        )
