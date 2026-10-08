from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from financial_interpreter.modules.finance.category_suggestions import (
    suggest_categories,
)
from financial_interpreter.modules.finance.domain import Transaction

from .ports import TransactionDetailRepository


class TransactionDetailNotFound(LookupError):
    pass


class TransactionTagReader(Protocol):
    def list(self, transaction_id: str) -> list[str]: ...


@dataclass(frozen=True)
class TransactionDetail:
    transaction: Transaction
    account: dict[str, Any] | None
    tags: list[str]
    suggestions: list[dict[str, Any]]
    parent: Transaction | None
    children: list[Transaction]


class TransactionDetailService:
    """Loads transaction context for the review/detail screen."""

    def __init__(
        self,
        repository: TransactionDetailRepository,
        category_catalog: dict[str, dict[str, list[str]]],
        tags: TransactionTagReader,
    ) -> None:
        self.repository = repository
        self.category_catalog = category_catalog
        self.tags = tags

    def get(self, transaction_id: str) -> TransactionDetail:
        transaction = self.repository.get(transaction_id)
        if transaction is None:
            raise TransactionDetailNotFound(transaction_id)

        all_transactions = self.repository.list(include_replaced=True)
        all_by_id = {item.id: item for item in all_transactions}
        account = next(
            (
                item
                for item in self.repository.list_accounts()
                if item["account_id"] == transaction.account_id
            ),
            None,
        )
        parent = all_by_id.get(transaction.parent_id) if transaction.parent_id else None
        children = [item for item in all_transactions if item.parent_id == transaction.id]
        return TransactionDetail(
            transaction=transaction,
            account=account,
            tags=self.tags.list(transaction.id),
            suggestions=suggest_categories(
                transaction,
                all_transactions,
                self.category_catalog,
            ),
            parent=parent,
            children=children,
        )
