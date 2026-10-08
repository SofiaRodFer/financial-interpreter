"""PostgreSQL adapter for user-entered transactions and their accounts."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import ManualTransactionRepository
from .account_persistence import PostgresAccountPersistenceRepository
from .session import PostgresDatabase
from .transaction_writes import PostgresTransactionWriteRepository


class PostgresManualTransactionRepository(ManualTransactionRepository):
    """Persist manual transactions and account metadata within one owner scope."""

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

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None:
        """Upsert by source key while retaining the stable existing transaction ID."""
        self._writer.upsert(transaction, preserve_local=preserve_local)
