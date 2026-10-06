from __future__ import annotations

from datetime import date
from typing import Protocol

from ...classification_rules import ClassificationRule, ExclusionRule
from ...domain import Transaction


class TransactionQueryRepository(Protocol):
    """Read operations required by the transaction-list use case."""

    def list(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        include_replaced: bool = False,
    ) -> list[Transaction]: ...


class TransactionClassificationRepository(Protocol):
    """Read and write operations required by explicit manual classification."""

    def get(self, transaction_id: str) -> Transaction | None: ...

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...


class TransactionRuleRepository(Protocol):
    """Rule reads required when new or existing transactions are evaluated."""

    def list_rules(self) -> list[ClassificationRule]: ...

    def list_exclusion_rules(self) -> list[ExclusionRule]: ...


class TransactionRuleReapplicationRepository(Protocol):
    """Transactions that can be evaluated again after a rule set changes."""

    def list(self) -> list[Transaction]: ...

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...
