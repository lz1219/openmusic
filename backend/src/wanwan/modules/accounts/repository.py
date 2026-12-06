from collections.abc import Sequence

from psycopg import Connection
from psycopg.rows import dict_row

from wanwan.modules.accounts.models import LegacyAccount


class AccountImportConflict(RuntimeError):
    pass


def import_accounts(connection: Connection, accounts: Sequence[LegacyAccount]) -> int:
    created = 0
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        for account in sorted(accounts, key=lambda entry: entry.id):
            row = account.sql_account()
            identities = account.sql_identities()
            cursor.execute(
                """
                INSERT INTO wanwan.account (
                    id, email, email_verified_at_ms, nickname, room_user_id, password_salt,
                    password_hash, created_at_ms, updated_at_ms, deleted_at_ms, deletion_pending
                ) VALUES (
                    %(id)s, %(email)s, %(email_verified_at_ms)s, %(nickname)s,
                    %(room_user_id)s, %(password_salt)s, %(password_hash)s, %(created_at_ms)s,
                    %(updated_at_ms)s, %(deleted_at_ms)s, %(deletion_pending)s
                ) ON CONFLICT (id) DO NOTHING RETURNING id
                """,
                row,
            )
            if cursor.fetchone() is not None:
                if identities:
                    cursor.executemany(
                        """
                        INSERT INTO wanwan.account_identity (
                            account_id, provider, subject, username, avatar_url, linked_at_ms
                        ) VALUES (
                            %(account_id)s, %(provider)s, %(subject)s, %(username)s,
                            %(avatar_url)s, %(linked_at_ms)s
                        )
                        """,
                        [
                            {**identity, "account_id": account.id}
                            for identity in identities
                        ],
                    )
                created += 1
                continue

            cursor.execute(
                """
                SELECT id, email, email_verified_at_ms, nickname, room_user_id,
                       password_salt, password_hash, created_at_ms, updated_at_ms,
                       deleted_at_ms, deletion_pending
                FROM wanwan.account WHERE id = %s FOR UPDATE
                """,
                (account.id,),
            )
            if cursor.fetchone() != row:
                raise AccountImportConflict(
                    "Existing account record differs from the import"
                )
            cursor.execute(
                """
                SELECT provider, subject, username, avatar_url, linked_at_ms
                FROM wanwan.account_identity WHERE account_id = %s ORDER BY provider
                """,
                (account.id,),
            )
            if cursor.fetchall() != identities:
                raise AccountImportConflict(
                    "Existing account identities differ from the import"
                )
    return created
