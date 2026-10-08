from __future__ import annotations

from dataclasses import replace

from financial_interpreter.modules.finance.domain import Transaction

from .ports import TransactionLifecycleRepository


class TransactionLifecycleNotFound(LookupError):
    pass


class TransactionLifecycleService:
    """Applies explicit user exclude/restore choices to transaction lifecycle state."""

    def __init__(self, repository: TransactionLifecycleRepository) -> None:
        self.repository = repository

    def exclude(self, transaction_id: str) -> Transaction:
        transaction = self._get(transaction_id)
        updated = replace(
            transaction,
            excluded=True,
            status="excluded",
            classification_origin="manual",
        )
        self.repository.upsert(updated, preserve_local=False)
        return updated

    def restore(self, transaction_id: str) -> Transaction:
        transaction = self._get(transaction_id)
        updated = replace(
            transaction,
            excluded=False,
            status="pending",
            classification_origin="manual",
        )
        self.repository.upsert(updated, preserve_local=False)
        return updated

    def _get(self, transaction_id: str) -> Transaction:
        transaction = self.repository.get(transaction_id)
        if transaction is None:
            raise TransactionLifecycleNotFound(transaction_id)
        return transaction
