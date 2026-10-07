"""PostgreSQL adapter for user-entered transactions and their accounts."""

from __future__ import annotations

import json
from dataclasses import fields, replace
from typing import Any
from uuid import UUID

from ...domain import Transaction
from ...modules.finance.ports import ManualTransactionRepository
from .decision_merge import preserve_local_transaction_decisions
from .mappers import TRANSACTION_SELECT_COLUMNS, transaction_from_postgres_row
from .session import PostgresDatabase
from .transaction_listing import PostgresTransactionListingRepository

_TRANSACTION_FIELDS = tuple(field.name for field in fields(Transaction))
_SOURCE_KEY_INDEX = _TRANSACTION_FIELDS.index("source_category")
_TRANSACTION_WRITE_FIELDS = (
    *_TRANSACTION_FIELDS[:_SOURCE_KEY_INDEX],
    "source_key",
    *_TRANSACTION_FIELDS[_SOURCE_KEY_INDEX:],
)
_TRANSACTION_COLUMNS = tuple(
    "raw_json" if field_name == "raw" else field_name
    for field_name in _TRANSACTION_WRITE_FIELDS
)
_TRANSACTION_PLACEHOLDERS = tuple(
    "%s::jsonb" if field_name == "raw" else "%s"
    for field_name in _TRANSACTION_WRITE_FIELDS
)
_TRANSACTION_UPDATES = tuple(
    f"{column} = EXCLUDED.{column}"
    for field_name, column in zip(
        _TRANSACTION_WRITE_FIELDS, _TRANSACTION_COLUMNS, strict=True
    )
    if field_name != "id"
)


class PostgresManualTransactionRepository(ManualTransactionRepository):
    """Persist manual transactions and account metadata within one owner scope."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list_accounts(self) -> list[dict[str, Any]]:
        return PostgresTransactionListingRepository(
            self._database, self._owner_id
        ).list_accounts()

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

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None:
        """Upsert by source key while retaining the stable existing transaction ID."""
        values = [
            transaction.source_key
            if field_name == "source_key"
            else json.dumps(transaction.raw, ensure_ascii=False)
            if field_name == "raw"
            else getattr(transaction, field_name)
            for field_name in _TRANSACTION_WRITE_FIELDS
        ]
        columns = ", ".join(("owner_id", *_TRANSACTION_COLUMNS))
        placeholders = ", ".join(("%s", *_TRANSACTION_PLACEHOLDERS))
        updates = ", ".join(
            (
                *_TRANSACTION_UPDATES,
                "updated_at = to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')",
            )
        )

        with self._database.owner_transaction(self._owner_id) as connection:
            lock_key = f"{self._owner_id}:{transaction.source_key}"
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (lock_key,),
            )
            row = connection.execute(
                f"SELECT {TRANSACTION_SELECT_COLUMNS} FROM finance.transactions "
                "WHERE owner_id = %s AND source_key = %s FOR UPDATE",
                (self._owner_id, transaction.source_key),
            ).fetchone()
            if row is not None:
                existing = transaction_from_postgres_row(row)
                transaction = (
                    preserve_local_transaction_decisions(existing, transaction)
                    if preserve_local
                    else replace(transaction, id=existing.id)
                )
                values = [
                    transaction.source_key
                    if field_name == "source_key"
                    else json.dumps(transaction.raw, ensure_ascii=False)
                    if field_name == "raw"
                    else getattr(transaction, field_name)
                    for field_name in _TRANSACTION_WRITE_FIELDS
                ]

            connection.execute(
                f"INSERT INTO finance.transactions ({columns}) "
                f"VALUES ({placeholders}) "
                f"ON CONFLICT (owner_id, id) DO UPDATE SET {updates}",
                (self._owner_id, *values),
            )
