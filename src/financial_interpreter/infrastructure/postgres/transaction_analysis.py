"""PostgreSQL read adapter for financial analysis and investment history."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction

from ...modules.finance.ports import TransactionAnalysisRepository
from .session import PostgresDatabase
from .transaction_listing import PostgresTransactionListingRepository

_INVESTMENT_SNAPSHOT_FIELDS = (
    "investment_id",
    "captured_on",
    "item_id",
    "name",
    "type",
    "subtype",
    "institution",
    "balance",
    "currency",
    "amount_original",
    "amount_profit",
    "amount_withdrawal",
    "due_date",
    "grace_period_date",
    "issuer",
    "rate",
    "rate_type",
    "fixed_annual_rate",
    "investment_status",
    "annual_rate",
    "last_month_rate",
    "last_twelve_months_rate",
    "updated_at",
    "raw_json",
)
_INVESTMENT_SNAPSHOT_COLUMNS = ", ".join(_INVESTMENT_SNAPSHOT_FIELDS)


class PostgresTransactionAnalysisRepository(TransactionAnalysisRepository):
    """Read the owner's operational ledger and investment snapshots."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list(self) -> list[Transaction]:
        return PostgresTransactionListingRepository(
            self._database, self._owner_id
        ).list()

    def list_investment_snapshots(self) -> list[dict[str, Any]]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                f"SELECT {_INVESTMENT_SNAPSHOT_COLUMNS} "
                "FROM finance.investment_snapshots "
                "WHERE owner_id = %s "
                "ORDER BY captured_on, investment_id",
                (self._owner_id,),
            ).fetchall()
        return [
            dict(zip(_INVESTMENT_SNAPSHOT_FIELDS, row, strict=True)) for row in rows
        ]
