"""PostgreSQL adapter for stable Bradesco statement reimports."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import BradescoTransactionImportRepository
from ...modules.finance.temporal_backfill import reconcile_derived_temporal_fields
from .account_persistence import PostgresAccountPersistenceRepository
from .mappers import TRANSACTION_SELECT_COLUMNS, transaction_from_postgres_row
from .session import PostgresDatabase
from .transaction_writes import PostgresTransactionWriteRepository


class PostgresBradescoTransactionImportRepository(BradescoTransactionImportRepository):
    """Reconcile statement rows and derived dates in one owner transaction."""

    __slots__ = ("_accounts", "_database", "_owner_id", "_writer")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))
        self._accounts = PostgresAccountPersistenceRepository(database, self._owner_id)
        self._writer = PostgresTransactionWriteRepository(database, self._owner_id)

    def list_accounts(self) -> list[dict[str, Any]]:
        return self._accounts.list_accounts()

    def save_account(self, account: dict[str, Any]) -> None:
        self._accounts.save_account(account)

    def import_bradesco_transactions(
        self, transactions: Iterable[Transaction]
    ) -> dict[str, Any]:
        items = {item.source_key: item for item in transactions}
        if any(item.source != "bradesco_pdf" for item in items.values()):
            raise ValueError(
                "Esta importação aceita apenas transações de fatura Bradesco"
            )
        if not items:
            return self._summary()

        with self._database.owner_transaction(self._owner_id) as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{self._owner_id}:bradesco-import",),
            )
            rows = connection.execute(
                f"SELECT {TRANSACTION_SELECT_COLUMNS} FROM finance.transactions "
                "WHERE owner_id = %s AND source = 'bradesco_pdf' FOR UPDATE",
                (self._owner_id,),
            ).fetchall()
            existing = {
                item.source_key: item
                for item in (transaction_from_postgres_row(row) for row in rows)
            }
            writes: list[Transaction] = []
            inserted = updated = unchanged = corrected_dates = 0
            for key, incoming in items.items():
                previous = existing.get(key)
                if previous is None:
                    writes.append(incoming)
                    inserted += 1
                    continue

                refreshed = replace(
                    previous,
                    occurred_on=incoming.occurred_on,
                    occurred_at=incoming.occurred_at,
                    purchase_date=incoming.purchase_date,
                    installment_number=incoming.installment_number,
                    total_installments=incoming.total_installments,
                    raw={**previous.raw, **incoming.raw},
                )
                if refreshed == previous:
                    unchanged += 1
                    continue
                corrected_dates += previous.occurred_on != refreshed.occurred_on
                updated += 1
                writes.append(refreshed)

            related_updated = 0
            if corrected_dates:
                all_rows = connection.execute(
                    f"SELECT {TRANSACTION_SELECT_COLUMNS} "
                    "FROM finance.transactions WHERE owner_id = %s",
                    (self._owner_id,),
                ).fetchall()
                by_id = {
                    item.id: item
                    for item in (transaction_from_postgres_row(row) for row in all_rows)
                }
                by_id.update({item.id: item for item in writes})
                related = reconcile_derived_temporal_fields(by_id.values())
                related_updated = len(related)
                writes.extend(related)

            self._writer.upsert_many_in_connection(
                connection, writes, preserve_local=True
            )
        return self._summary(
            inserted=inserted,
            updated=updated,
            unchanged=unchanged,
            corrected_dates=corrected_dates,
            related_updated=related_updated,
        )

    @staticmethod
    def _summary(
        *,
        inserted: int = 0,
        updated: int = 0,
        unchanged: int = 0,
        corrected_dates: int = 0,
        related_updated: int = 0,
    ) -> dict[str, Any]:
        return {
            "inserted": inserted,
            "updated": updated,
            "unchanged": unchanged,
            "corrected_dates": corrected_dates,
            "related_updated": related_updated,
            # Hosted PostgreSQL backup is provider policy, not a local file path.
            "backup_path": None,
        }
