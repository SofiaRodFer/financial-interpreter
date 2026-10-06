from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from ...category_suggestions import suggest_categories
from ...domain import Transaction
from .ports import TransactionQueryRepository


@dataclass(frozen=True)
class ListedTransaction:
    transaction: Transaction
    smart_suggestions: list[dict[str, Any]]


class TransactionListingService:
    """Loads visible transactions and optional history-based suggestions."""

    def __init__(
        self,
        repository: TransactionQueryRepository,
        category_catalog: dict[str, dict[str, list[str]]],
    ) -> None:
        self.repository = repository
        self.category_catalog = category_catalog

    def list_transactions(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        include_suggestions: bool = True,
    ) -> list[ListedTransaction]:
        # Suggestions compare visible rows against full stored history, just as
        # the existing API did. Skipping them avoids the additional history scan.
        history = self.repository.list() if include_suggestions else []
        listed: list[ListedTransaction] = []
        for transaction in self.repository.list(start, end):
            if transaction.status in {"consolidated", "split"}:
                continue
            suggestions = []
            if include_suggestions and transaction.classification_origin not in {
                "manual",
                "rule",
                "system",
            }:
                suggestions = suggest_categories(
                    transaction,
                    history,
                    self.category_catalog,
                    limit=1,
                )
            listed.append(ListedTransaction(transaction, suggestions))
        return listed
