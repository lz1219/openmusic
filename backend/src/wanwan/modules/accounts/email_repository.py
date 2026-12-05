from dataclasses import asdict

from psycopg import Error
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from wanwan.modules.accounts.email_auth import (
    EmailAccount,
    EmailAuthError,
    EmailCredential,
)
from wanwan.modules.accounts.passwords import LegacyPassword


class PostgresEmailAccounts:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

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
