"""PostgreSQL adapter for user classification and lifecycle decisions."""

from __future__ import annotations

from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import (
    TransactionClassificationRepository,
    TransactionLifecycleRepository,
    TransactionRuleReapplicationRepository,
)
from .decision_merge import preserve_local_transaction_decisions
from .mappers import TRANSACTION_SELECT_COLUMNS, transaction_from_postgres_row
from .session import PostgresDatabase
from .transaction_listing import PostgresTransactionListingRepository


class PostgresTransactionDecisionRepository(
    TransactionClassificationRepository,
    TransactionLifecycleRepository,
    TransactionRuleReapplicationRepository,
):
    """Persist only user-owned decision fields in the authenticated owner's scope.

    Provider data and export metadata stay untouched. This adapter is intended
    for the classification and lifecycle use cases, not provider synchronization.
    """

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

    def list(self) -> list[Transaction]:
        """Return operational transactions eligible for rule reapplication."""
        return PostgresTransactionListingRepository(
            self._database, self._owner_id
        ).list()

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None:
        """Update decision fields on an existing row without replacing provider data."""
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                f"SELECT {TRANSACTION_SELECT_COLUMNS} FROM finance.transactions "
                "WHERE owner_id = %s AND id = %s FOR UPDATE",
                (self._owner_id, transaction.id),
            ).fetchone()
            if row is None:
                raise KeyError(transaction.id)

            existing = transaction_from_postgres_row(row)
            if preserve_local:
                transaction = preserve_local_transaction_decisions(
                    existing, transaction
                )

            updated = connection.execute(
                """
                UPDATE finance.transactions SET
                    source_category = %s,
                    category = %s,
                    expense_category = %s,
                    transaction_category = %s,
                    transaction_subcategory = %s,
                    classification_origin = %s,
                    status = %s,
                    excluded = %s,
                    parent_id = %s,
                    superseded_by = %s,
                    updated_at = to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
                WHERE owner_id = %s AND id = %s
                """,
                (
                    transaction.source_category,
                    transaction.category,
                    transaction.expense_category,
                    transaction.transaction_category,
                    transaction.transaction_subcategory,
                    transaction.classification_origin,
                    transaction.status,
                    transaction.excluded,
                    transaction.parent_id,
                    transaction.superseded_by,
                    self._owner_id,
                    transaction.id,
                ),
            )
            if updated.rowcount != 1:
                raise KeyError(transaction.id)
