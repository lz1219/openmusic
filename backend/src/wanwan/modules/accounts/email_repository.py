from dataclasses import asdict

from psycopg import Error
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from wanwan.modules.accounts.email_auth import (
    EmailAccount,
    EmailAuthError,
    EmailCredential,
    SessionAccountProfile,
)
from wanwan.modules.accounts.passwords import LegacyPassword


class PostgresEmailAccounts:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def require_session_schema(self) -> None:
        try:
            with self._pool.connection() as connection:
                connection.execute(
                    "SELECT session_generation FROM wanwan.account LIMIT 0"
                )
        except (Error, PoolTimeout, TooManyRequests):
            raise RuntimeError(
                "Device sessions require an accessible Flyway V14 schema"
            ) from None

    def find_profile(self, account_id: str) -> SessionAccountProfile | None:
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    """
                    SELECT a.id, a.email, a.email_verified_at_ms, a.nickname, a.room_user_id, a.created_at_ms,
                           a.session_generation,
                           a.password_hash IS NOT NULL AS has_password,
                           COALESCE((SELECT jsonb_agg(jsonb_build_object('provider', i.provider,
                              'username', i.username, 'avatarUrl', i.avatar_url, 'linkedAt', i.linked_at_ms)
                              ORDER BY i.provider) FROM wanwan.account_identity i WHERE i.account_id = a.id), '[]'::jsonb) AS identities
                    FROM wanwan.account a WHERE a.id = %s AND a.deleted_at_ms IS NULL
                    """,
                    (account_id,),
                )
                row = cursor.fetchone()
        except (Error, PoolTimeout, TooManyRequests):
            raise EmailAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None
        if row is None:
            return None
        has_password = row.pop("has_password")
        identities = tuple(row.pop("identities"))
        account = EmailAccount(**row)
        if account.email is None:
            return (
                SessionAccountProfile(account, has_password, identities)
                if identities
                else None
            )
        email_identity = {
            "provider": "email",
            "username": "",
            "avatarUrl": "",
            "linkedAt": account.email_verified_at_ms or account.created_at_ms,
        }
        return SessionAccountProfile(
            account, has_password, (email_identity, *identities)
        )

    def update_nickname(
        self,
        account_id: str,
        nickname: str,
        generation: int,
        initialize_only: bool,
    ) -> SessionAccountProfile | None:
        try:
            with self._pool.connection() as connection:
                row = connection.execute(
                    """
                    UPDATE wanwan.account
                    SET nickname = %s,
                        updated_at_ms = greatest(
                            updated_at_ms,
                            (extract(epoch FROM clock_timestamp()) * 1000)::bigint
                        )
                    WHERE id = %s AND deleted_at_ms IS NULL
                      AND session_generation = %s
                      AND (%s = false OR nickname = '')
                    RETURNING id
                    """,
                    (nickname, account_id, generation, initialize_only),
                ).fetchone()
                if row is None:
                    existing = connection.execute(
                        """
                        SELECT id FROM wanwan.account
                        WHERE id = %s AND deleted_at_ms IS NULL
                          AND session_generation = %s
                        """,
                        (account_id, generation),
                    ).fetchone()
                    if existing is None:
                        return None
        except (Error, PoolTimeout, TooManyRequests):
            raise EmailAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None
        return self.find_profile(account_id)

    def email_exists(self, email: str) -> bool:
        try:
            with self._pool.connection() as connection:
                row = connection.execute(
                    "SELECT 1 FROM wanwan.account WHERE email = %s AND deleted_at_ms IS NULL",
                    (email,),
                ).fetchone()
            return row is not None
        except (Error, PoolTimeout, TooManyRequests):
            raise EmailAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None

    def find_by_email(self, email: str) -> EmailCredential | None:
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    """
                    SELECT id, email, email_verified_at_ms, nickname, room_user_id, created_at_ms,
                           session_generation,
                           password_salt, password_hash
                    FROM wanwan.account WHERE email = %s AND deleted_at_ms IS NULL
                    """,
                    (email,),
                )
                row = cursor.fetchone()
        except (Error, PoolTimeout, TooManyRequests):
            raise EmailAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None
        if row is None:
            return None
        salt, password_hash = row.pop("password_salt"), row.pop("password_hash")
        password = LegacyPassword(salt=salt, hash=password_hash) if salt else None
        return EmailCredential(EmailAccount(**row), password)

    def replace_password(
        self, account: EmailAccount, password: LegacyPassword
    ) -> int | None:
        try:
            with self._pool.connection() as connection:
                row = connection.execute(
                    """
                    UPDATE wanwan.account SET password_salt = %s, password_hash = %s,
                        session_generation = session_generation + 1,
                        updated_at_ms = greatest(updated_at_ms, (extract(epoch FROM clock_timestamp()) * 1000)::bigint)
                    WHERE id = %s AND email = %s AND deleted_at_ms IS NULL
                      AND email_verified_at_ms > 0 AND password_hash IS NOT NULL
                      AND session_generation = %s
                    RETURNING session_generation
                    """,
                    (
                        password.salt,
                        password.hash,
                        account.id,
                        account.email,
                        account.session_generation,
                    ),
                ).fetchone()
                return row[0] if row else None
        except (Error, PoolTimeout, TooManyRequests):
            raise EmailAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None

    def create_with_email(
        self, account: EmailAccount, password: LegacyPassword
    ) -> bool:
        values = {
            **asdict(account),
            "password_salt": password.salt,
            "password_hash": password.hash,
        }
        try:
            with self._pool.connection() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO wanwan.account (
                        id, email, email_verified_at_ms, nickname, room_user_id, password_salt,
                        password_hash, created_at_ms, updated_at_ms
                    ) VALUES (
                        %(id)s, %(email)s, %(email_verified_at_ms)s, %(nickname)s, %(room_user_id)s,
                        %(password_salt)s, %(password_hash)s, %(created_at_ms)s, %(created_at_ms)s
                    ) ON CONFLICT (email) DO NOTHING RETURNING id
                    """,
                    values,
                )
                return cursor.fetchone() is not None
        except (Error, PoolTimeout, TooManyRequests):
            raise EmailAuthError("ACCOUNT_STORAGE_UNAVAILABLE", 503) from None
