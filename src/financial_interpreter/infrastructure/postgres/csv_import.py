"""PostgreSQL adapter for CSV-imported transactions and account metadata."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import CSVTransactionImportRepository
from .account_persistence import PostgresAccountPersistenceRepository
from .session import PostgresDatabase
from .transaction_writes import PostgresTransactionWriteRepository


class PostgresCSVTransactionImportRepository(CSVTransactionImportRepository):
    """Persist imported batches and inferred accounts for one owner."""

    __slots__ = ("_accounts", "_writer")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        authenticated_owner_id = UUID(str(owner_id))
        self._accounts = PostgresAccountPersistenceRepository(
            database, authenticated_owner_id
        )
        self._writer = PostgresTransactionWriteRepository(
            database, authenticated_owner_id
        )

    def list_accounts(self) -> list[dict[str, Any]]:
        return self._accounts.list_accounts()

    def save_account(self, account: dict[str, Any]) -> None:
        self._accounts.save_account(account)

    def upsert_many(self, transactions: Iterable[Transaction]) -> None:
        self._writer.upsert_many(transactions, preserve_local=True)
