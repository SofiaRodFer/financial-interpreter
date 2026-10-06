from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from ...domain import Transaction
from .ports import TransactionClassificationRepository


class InvalidClassificationPath(ValueError):
    pass


class TransactionNotFound(LookupError):
    pass


class TransactionsNotFound(LookupError):
    def __init__(self, transaction_ids: list[str]) -> None:
        super().__init__(", ".join(transaction_ids))
        self.transaction_ids = tuple(transaction_ids)


class TransactionClassificationService:
    """Applies explicit user choices while preserving transaction state."""

    def __init__(
        self,
        repository: TransactionClassificationRepository,
        category_catalog: dict[str, dict[str, list[str]]],
    ) -> None:
        self.repository = repository
        self.category_catalog = category_catalog

    def classify(
        self,
        transaction_id: str,
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> Transaction:
        item = self.repository.get(transaction_id)
        if item is None:
            raise TransactionNotFound(transaction_id)
        self._validate_path(expense_category, transaction_category, transaction_subcategory)
        updated = self._classified(
            item,
            expense_category,
            transaction_category,
            transaction_subcategory,
        )
        self.repository.upsert(updated, preserve_local=False)
        return updated

    def classify_many(
        self,
        transaction_ids: Iterable[str],
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> list[Transaction]:
        unique_ids = list(dict.fromkeys(transaction_ids))
        if not unique_ids:
            raise ValueError("Selecione ao menos uma transação")
        self._validate_path(expense_category, transaction_category, transaction_subcategory)

        items = [self.repository.get(transaction_id) for transaction_id in unique_ids]
        missing = [
            transaction_id
            for transaction_id, item in zip(unique_ids, items, strict=True)
            if item is None
        ]
        if missing:
            raise TransactionsNotFound(missing)

        updated_items = [
            self._classified(
                item,
                expense_category,
                transaction_category,
                transaction_subcategory,
            )
            for item in items
            if item is not None
        ]
        for item in updated_items:
            self.repository.upsert(item, preserve_local=False)
        return updated_items

    def _validate_path(
        self,
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> None:
        subcategories = self.category_catalog.get(expense_category, {}).get(transaction_category)
        if subcategories is None or transaction_subcategory not in subcategories:
            raise InvalidClassificationPath("Classificação fora do catálogo")

    @staticmethod
    def _classified(
        item: Transaction,
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> Transaction:
        return replace(
            item,
            category=transaction_subcategory,
            expense_category=expense_category,
            transaction_category=transaction_category,
            transaction_subcategory=transaction_subcategory,
            classification_origin="manual",
        )
