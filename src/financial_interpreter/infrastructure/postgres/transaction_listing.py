"""PostgreSQL adapter for transaction listing and history-based suggestions."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import TransactionListingRepository
from .mappers import (
    ACCOUNT_SELECT_COLUMNS,
    TRANSACTION_SELECT_COLUMNS,
    account_from_postgres_row,
    transaction_from_postgres_row,
)
from .session import PostgresDatabase


class PostgresTransactionListingRepository(TransactionListingRepository):
    """Read data for an owner resolved from server-side authentication."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def get(self, transaction_id: str) -> Transaction | None:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                f"SELECT {TRANSACTION_SELECT_COLUMNS} FROM finance.transactions "
                "WHERE owner_id = %s AND id = %s",
                (self._owner_id, transaction_id),
            ).fetchone()
        return transaction_from_postgres_row(row) if row is not None else None

    def list(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        include_replaced: bool = False,
        include_source_deleted: bool = False,
    ) -> list[Transaction]:
        clauses = ["owner_id = %s"]
        parameters: list[Any] = [self._owner_id]
        if start is not None:
            clauses.append("occurred_on >= %s")
            parameters.append(start)
        if end is not None:
            clauses.append("occurred_on <= %s")
            parameters.append(end)
        if not include_replaced:
            clauses.append("status != 'replaced'")
        if not include_source_deleted:
            clauses.append("source_deleted_at IS NULL")

        query = (
            f"SELECT {TRANSACTION_SELECT_COLUMNS} FROM finance.transactions "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY occurred_on, "
            "COALESCE(occurred_at, source_created_at, source_updated_at, "
            "occurred_on::text), id"
        )
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [transaction_from_postgres_row(row) for row in rows]

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                f"SELECT {ACCOUNT_SELECT_COLUMNS} FROM finance.accounts "
                "WHERE owner_id = %s ORDER BY created_at, account_id",
                (self._owner_id,),
            ).fetchall()
        return [account_from_postgres_row(row) for row in rows]
