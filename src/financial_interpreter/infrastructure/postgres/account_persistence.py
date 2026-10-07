"""PostgreSQL persistence for financial account metadata."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from ...modules.finance.account_persistence import AccountPersistenceRepository
from .mappers import ACCOUNT_SELECT_COLUMNS, account_from_postgres_row
from .session import PostgresDatabase


class PostgresAccountPersistenceRepository(AccountPersistenceRepository):
    """Persist provider account metadata within one authenticated owner scope."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                f"SELECT {ACCOUNT_SELECT_COLUMNS} FROM finance.accounts "
                "WHERE owner_id = %s ORDER BY created_at, account_id",
                (self._owner_id,),
            ).fetchall()
        return [account_from_postgres_row(row) for row in rows]

    def save_account(self, account: dict[str, Any]) -> None:
        account_id = str(account.get("account_id") or "").strip()
        if not account_id:
            raise ValueError("Uma conta precisa de account_id")
        raw_json = json.dumps(account.get("raw") or {}, ensure_ascii=False)
        with self._database.owner_transaction(self._owner_id) as connection:
            connection.execute(
                """
                INSERT INTO finance.accounts (
                    owner_id, account_id, source, item_id, institution, type, subtype,
                    number, api_name, marketing_name, currency, alias, raw_json
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb
                )
                ON CONFLICT (owner_id, account_id) DO UPDATE SET
                    source = EXCLUDED.source,
                    item_id = EXCLUDED.item_id,
                    institution = EXCLUDED.institution,
                    type = EXCLUDED.type,
                    subtype = EXCLUDED.subtype,
                    number = EXCLUDED.number,
                    api_name = EXCLUDED.api_name,
                    marketing_name = EXCLUDED.marketing_name,
                    currency = EXCLUDED.currency,
                    raw_json = EXCLUDED.raw_json,
                    updated_at = to_char(
                        now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'
                    )
                """,
                (
                    self._owner_id,
                    account_id,
                    str(account.get("source") or "unknown"),
                    account.get("item_id"),
                    account.get("institution"),
                    account.get("type"),
                    account.get("subtype"),
                    account.get("number"),
                    account.get("api_name"),
                    account.get("marketing_name"),
                    account.get("currency"),
                    account.get("alias"),
                    raw_json,
                ),
            )
