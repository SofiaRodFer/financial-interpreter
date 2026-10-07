"""PostgreSQL adapter for user classification and lifecycle decisions."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from ...domain import Transaction
from ...modules.finance.ports import (
    TransactionClassificationRepository,
    TransactionLifecycleRepository,
    TransactionRuleReapplicationRepository,
)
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
                transaction = self._preserve_local_decisions(existing, transaction)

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

    @staticmethod
    def _preserve_local_decisions(
        existing: Transaction,
        incoming: Transaction,
    ) -> Transaction:
        existing_is_local = existing.classification_origin in {"manual", "system"} or (
            existing.category is not None and existing.classification_origin is None
        )
        existing_has_local_lifecycle = (
            existing.excluded
            or existing.status in {"consolidated", "split", "replaced"}
            or existing.parent_id is not None
            or existing.superseded_by is not None
        )
        return replace(
            incoming,
            id=existing.id,
            source_category=(
                incoming.source_category or existing.source_category
                if existing_is_local
                else incoming.source_category
            ),
            category=existing.category if existing_is_local else incoming.category,
            expense_category=(
                existing.expense_category
                if existing_is_local
                else incoming.expense_category
            ),
            transaction_category=(
                existing.transaction_category
                if existing_is_local
                else incoming.transaction_category
            ),
            transaction_subcategory=(
                existing.transaction_subcategory
                if existing_is_local
                else incoming.transaction_subcategory
            ),
            classification_origin=(
                existing.classification_origin or "manual"
                if existing_is_local
                else incoming.classification_origin
            ),
            status=existing.status if existing_has_local_lifecycle else incoming.status,
            excluded=existing.excluded
            if existing_has_local_lifecycle
            else incoming.excluded,
            parent_id=existing.parent_id
            if existing_has_local_lifecycle
            else incoming.parent_id,
            superseded_by=(
                existing.superseded_by
                if existing_has_local_lifecycle
                else incoming.superseded_by
            ),
        )
