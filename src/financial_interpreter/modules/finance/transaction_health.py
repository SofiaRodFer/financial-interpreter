from __future__ import annotations

from dataclasses import dataclass

from .ports import TransactionQueryRepository


@dataclass(frozen=True)
class TransactionHealthMetrics:
    transaction_count: int
    pending_count: int
    exportable_count: int


class TransactionHealthService:
    """Calculates the financial counters exposed by the health endpoint."""

    def __init__(self, repository: TransactionQueryRepository) -> None:
        self.repository = repository

    def summarize(self) -> TransactionHealthMetrics:
        transactions = self.repository.list()
        return TransactionHealthMetrics(
            transaction_count=len(transactions),
            pending_count=sum(item.status == "pending" for item in transactions),
            exportable_count=sum(item.exportable for item in transactions),
        )
