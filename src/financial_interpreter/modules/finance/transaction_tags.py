from __future__ import annotations

from collections.abc import Iterable

from .ports import TransactionTagRepository


class TransactionTagsNotFound(LookupError):
    pass


class TransactionTagsValidationError(ValueError):
    pass


class TransactionTagService:
    """Reads or replaces normalized tags attached to one transaction."""

    def __init__(self, repository: TransactionTagRepository) -> None:
        self.repository = repository

    def list(self, transaction_id: str) -> list[str]:
        return self.repository.list_tags(transaction_id)

    def replace(self, transaction_id: str, tags: Iterable[str]) -> list[str]:
        try:
            return self.repository.set_tags(transaction_id, tags)
        except KeyError as exc:
            raise TransactionTagsNotFound(transaction_id) from exc
        except ValueError as exc:
            raise TransactionTagsValidationError(str(exc)) from exc
