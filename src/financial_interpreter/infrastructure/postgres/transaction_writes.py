"""PostgreSQL adapter for atomic transaction persistence."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import fields, replace
from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from .decision_merge import preserve_local_transaction_decisions
from .mappers import TRANSACTION_SELECT_COLUMNS, transaction_from_postgres_row
from .session import PostgresDatabase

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


class PostgresTransactionWriteRepository:
    """Write transactions for one owner, atomically when rows are related."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None:
        """Upsert by source key while retaining the stable existing transaction ID."""
        self.upsert_many((transaction,), preserve_local=preserve_local)

    def upsert_many(
        self,
        transactions: Iterable[Transaction],
        *,
        preserve_local: bool = True,
        expected: dict[str, Transaction] | None = None,
    ) -> None:
        """Upsert related rows atomically, including deferred parent references."""
        items = list(transactions)
        if not items:
            return

        with self._database.owner_transaction(self._owner_id) as connection:
            self.upsert_many_in_connection(
                connection, items, preserve_local=preserve_local, expected=expected
            )

    def upsert_many_in_connection(
        self,
        connection: Any,
        transactions: Iterable[Transaction],
        *,
        preserve_local: bool = True,
        expected: dict[str, Transaction] | None = None,
    ) -> None:
        """Upsert a batch inside a caller-owned, owner-scoped transaction."""
        items = list(transactions)
        if not items:
            return
        lock_keys = sorted(
            {f"{self._owner_id}:{transaction.source_key}" for transaction in items}
        )
        for lock_key in lock_keys:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (lock_key,),
            )
        for transaction in items:
            self._upsert_in_transaction(
                connection,
                transaction,
                preserve_local=preserve_local,
                expected=expected.get(transaction.id) if expected else None,
            )

    def _upsert_in_transaction(
        self,
        connection: Any,
        transaction: Transaction,
        *,
        preserve_local: bool,
        expected: Transaction | None = None,
    ) -> None:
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

        row = connection.execute(
            f"SELECT {TRANSACTION_SELECT_COLUMNS} FROM finance.transactions "
            "WHERE owner_id = %s AND source_key = %s FOR UPDATE",
            (self._owner_id, transaction.source_key),
        ).fetchone()
        if expected is not None and (row is None or transaction_from_postgres_row(row) != expected):
            raise ValueError("Uma transação foi alterada. Atualize a lista e tente novamente.")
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
