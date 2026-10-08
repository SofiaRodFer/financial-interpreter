from __future__ import annotations

from collections.abc import Iterable

from financial_interpreter.modules.finance.classification_rules import (
    apply_classification_rules,
    apply_exclusion_rules,
)
from financial_interpreter.modules.finance.domain import Transaction

from .ports import TransactionRuleRepository


class TransactionRuleApplicationService:
    """Applies exclusion rules before classification rules to a transaction batch."""

    def __init__(self, repository: TransactionRuleRepository) -> None:
        self.repository = repository

    def apply(self, transactions: Iterable[Transaction]) -> list[Transaction]:
        classification_rules = self.repository.list_rules()
        exclusion_rules = self.repository.list_exclusion_rules()
        applied: list[Transaction] = []
        for transaction in transactions:
            excluded = apply_exclusion_rules(transaction, exclusion_rules)
            applied.append(
                excluded
                if excluded.classification_origin == "exclusion_rule"
                else apply_classification_rules(excluded, classification_rules)
            )
        return applied
