import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from wanwan.modules.accounts.passwords import LegacyPassword


class LegacyIdentity(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    provider: Literal["email", "github", "linuxdo", "wechat"]
    subject: str = Field(min_length=1, max_length=256)
    username: str = Field(default="", max_length=128)
    avatar_url: str = Field(default="", alias="avatarUrl", max_length=2048)
    linked_at_ms: int = Field(default=0, alias="linkedAt", ge=0)


class LegacyAccount(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    id: str = Field(pattern=r"^acct_[A-Za-z0-9_-]{16,64}$")
    email: str | None = Field(default=None, max_length=254)
    email_verified_at_ms: int | None = Field(
        default=None, alias="emailVerifiedAt", gt=0
    )
    nickname: str = ""
    room_user_id: str | None = Field(
        default=None, alias="roomUserId", pattern=r"^[A-Za-z0-9_-]{8,64}$"
    )
    password: LegacyPassword | None = None
    created_at_ms: int = Field(default=0, alias="createdAt", ge=0)
    updated_at_ms: int | None = Field(default=None, alias="updatedAt", ge=0)
    deleted_at_ms: int | None = Field(default=None, alias="deletedAt", gt=0)
    deletion_pending: bool = Field(default=False, alias="deletionPending")
    identities: list[LegacyIdentity] = Field(default_factory=list, max_length=4)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_account(self) -> Self:
        if self.deleted_at_ms is not None:
            self.email = None
            self.nickname = ""
            self.email_verified_at_ms = None
            self.password = None
            self.identities = []
        elif self.deletion_pending:
            raise ValueError("deletion pending without deletion timestamp")

        if self.email is not None and not valid_email(self.email):
            raise ValueError("invalid account email")
        if self.email_verified_at_ms is not None and self.email is None:
            raise ValueError("verified account email is missing")
        if self.password is not None and self.email is None:
            raise ValueError("password account email is missing")

        providers = {identity.provider for identity in self.identities}
        if len(providers) != len(self.identities):
            raise ValueError("duplicate identity provider")
        for identity in self.identities:
            if (
                identity.provider == "email"
                and identity.subject.strip().lower() != self.email
            ):
                raise ValueError("email identity does not match its account")

        if self.updated_at_ms is None:
            self.updated_at_ms = max(self.created_at_ms, self.deleted_at_ms or 0)
        if self.updated_at_ms < self.created_at_ms:
            raise ValueError("invalid account timestamp order")
        return self

    def sql_account(self) -> dict:
        row = self.model_dump(exclude={"password", "identities"})
        row["password_salt"] = self.password.salt if self.password else None
        row["password_hash"] = self.password.hash if self.password else None
        return row

    def sql_identities(self) -> list[dict]:
        return [
            identity.model_dump()
            for identity in sorted(self.identities, key=lambda entry: entry.provider)
            if identity.provider != "email"
        ]


def valid_email(email: str) -> bool:
    return re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) is not None
