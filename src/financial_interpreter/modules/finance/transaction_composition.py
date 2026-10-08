from __future__ import annotations

from collections.abc import Iterable

from financial_interpreter.modules.finance.domain import (
    SplitPart,
    Transaction,
    join_transactions,
    split_transaction,
)

from .ports import TransactionCompositionRepository


class TransactionCompositionNotFound(LookupError):
    pass


class TransactionCompositionValidationError(ValueError):
    pass


class TransactionCompositionService:
    """Applies user-requested joins and splits through the transaction repository."""

    def __init__(self, repository: TransactionCompositionRepository) -> None:
        self.repository = repository

    def join(
        self,
        transaction_ids: Iterable[str],
        *,
        description: str,
        category: str | None = None,
        reporting_amount: str | None = None,
        reporting_currency: str | None = None,
    ) -> tuple[Transaction, tuple[Transaction, ...]]:
        items = [self.repository.get(item_id) for item_id in transaction_ids]
        if any(item is None for item in items):
            raise TransactionCompositionNotFound("Uma ou mais transações não foram encontradas")
        try:
            consolidated, children = join_transactions(
                [item for item in items if item is not None],
                description=description,
                category=category,
                reporting_amount=reporting_amount,
                reporting_currency=reporting_currency,
            )
        except ValueError as exc:
            raise TransactionCompositionValidationError(str(exc)) from exc
        self.repository.upsert_many([*children, consolidated])
        return consolidated, children

    def split(
        self,
        transaction_id: str,
        parts: Iterable[SplitPart],
    ) -> tuple[Transaction, tuple[Transaction, ...]]:
        transaction = self.repository.get(transaction_id)
        if transaction is None:
            raise TransactionCompositionNotFound(transaction_id)
        try:
            updated, children = split_transaction(transaction, parts)
        except ValueError as exc:
            raise TransactionCompositionValidationError(str(exc)) from exc
        self.repository.upsert_many([updated, *children])
        return updated, children
