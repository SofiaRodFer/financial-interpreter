"""PostgreSQL adapter for financial state used during Google Sheets export."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import TransactionSheetExportRepository
from .session import PostgresDatabase
from .transaction_listing import PostgresTransactionListingRepository
from .transaction_writes import PostgresTransactionWriteRepository


class PostgresTransactionSheetExportRepository(TransactionSheetExportRepository):
    """Read export rows and persist successful export metadata for one owner."""

    __slots__ = ("_listing", "_writer")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._listing = PostgresTransactionListingRepository(database, owner_id)
        self._writer = PostgresTransactionWriteRepository(database, owner_id)

    def list(
        self,
        *,
        include_replaced: bool = False,
        include_source_deleted: bool = False,
    ) -> list[Transaction]:
        return self._listing.list(
            include_replaced=include_replaced,
            include_source_deleted=include_source_deleted,
        )

    def list_accounts(self) -> list[dict[str, Any]]:
        return self._listing.list_accounts()

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None:
        self._writer.upsert(transaction, preserve_local=preserve_local)
