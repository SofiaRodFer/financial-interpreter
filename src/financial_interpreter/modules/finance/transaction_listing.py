from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from financial_interpreter.modules.finance.category_suggestions import (
    suggest_categories,
)
from financial_interpreter.modules.finance.domain import Transaction

from .ports import TransactionListingRepository


@dataclass(frozen=True)
class ListedTransaction:
    transaction: Transaction
    smart_suggestions: list[dict[str, Any]]
    account_alias: str | None
    account_exists: bool


class TransactionListingService:
    """Loads visible transactions and optional history-based suggestions."""

    def __init__(
        self,
        repository: TransactionListingRepository,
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
        accounts = {
            item["account_id"]: item for item in self.repository.list_accounts()
        }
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
            account = accounts.get(transaction.account_id)
            listed.append(
                ListedTransaction(
                    transaction=transaction,
                    smart_suggestions=suggestions,
                    account_alias=account.get("alias") if account else None,
                    account_exists=account is not None,
                )
            )
        return listed
