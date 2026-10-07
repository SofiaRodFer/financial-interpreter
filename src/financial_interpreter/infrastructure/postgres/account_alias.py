"""PostgreSQL adapter for the existing account-alias use case."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from .session import PostgresDatabase


class PostgresAccountAliasRepository:
    """Persist account aliases inside a trusted owner's RLS-scoped session."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def set_account_alias(self, account_id: str, alias: str | None) -> None:
        normalized_account_id = account_id.strip()
        if not normalized_account_id:
            raise ValueError("Informe a conta")

        normalized_alias = alias.strip() if alias and alias.strip() else None
        with self._database.owner_transaction(self._owner_id) as connection:
            connection.execute(
                """
                INSERT INTO finance.accounts (owner_id, account_id, source, alias)
                VALUES (%s, %s, 'local', %s)
                ON CONFLICT (owner_id, account_id) DO UPDATE SET
                    alias = EXCLUDED.alias,
                    updated_at = to_char(
                        now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'
                    )
                """,
                (self._owner_id, normalized_account_id, normalized_alias),
            )

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """
                SELECT account_id, source, item_id, institution, type, subtype,
                       number, api_name, marketing_name, currency, alias, raw_json
                FROM finance.accounts
                WHERE owner_id = %s AND account_id = %s
                """,
                (self._owner_id, account_id),
            ).fetchone()

        if row is None:
            return None

        return {
            "account_id": row[0],
            "source": row[1],
            "item_id": row[2],
            "institution": row[3],
            "type": row[4],
            "subtype": row[5],
            "number": row[6],
            "api_name": row[7],
            "marketing_name": row[8],
            "currency": row[9],
            "alias": row[10],
            "raw": row[11],
        }
