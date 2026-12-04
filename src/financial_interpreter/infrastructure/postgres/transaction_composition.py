"""PostgreSQL adapter for atomic transaction join and split persistence."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import TransactionCompositionRepository
from .session import PostgresDatabase
from .transaction_listing import PostgresTransactionListingRepository
from .transaction_writes import PostgresTransactionWriteRepository


class PostgresTransactionCompositionRepository(TransactionCompositionRepository):
    """Read and atomically persist related transaction rows for one owner."""

    __slots__ = ("_listing", "_writer")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._listing = PostgresTransactionListingRepository(database, owner_id)
        self._writer = PostgresTransactionWriteRepository(database, owner_id)

    def get(self, transaction_id: str) -> Transaction | None:
        return self._listing.get(transaction_id)

    def save_composition(
        self, transactions: Iterable[Transaction], *, originals: Iterable[Transaction]
    ) -> None:
        self._writer.upsert_many(
            transactions, preserve_local=False, expected={item.id: item for item in originals}
        )
