from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable
from uuid import uuid4

from .domain import Transaction, normalize_description


MATCH_TYPES = {"equals", "contains", "starts_with", "ends_with"}


@dataclass(frozen=True)
class ClassificationRule:
    id: str
    name: str
    match_type: str
    pattern: str
    expense_category: str
    transaction_category: str
    transaction_subcategory: str
    enabled: bool = True

    @classmethod
    def create(
        cls,
        *,
        name: str,
        match_type: str,
        pattern: str,
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> "ClassificationRule":
        return cls(
            id=str(uuid4()),
            name=name.strip(),
            match_type=match_type,
            pattern=pattern.strip(),
            expense_category=expense_category,
            transaction_category=transaction_category,
            transaction_subcategory=transaction_subcategory,
        )

    def matches(self, description: str) -> bool:
        if not self.enabled:
            return False
        candidate = normalize_description(description)
        pattern = normalize_description(self.pattern)
        if not pattern:
            return False
        if self.match_type == "equals":
            return candidate == pattern
        if self.match_type == "starts_with":
            return candidate.startswith(pattern)
        if self.match_type == "ends_with":
            return candidate.endswith(pattern)
        if self.match_type == "contains":
            return pattern in candidate
        return False


def apply_classification_rules(
    transaction: Transaction,
    rules: Iterable[ClassificationRule],
) -> Transaction:
    if transaction.classification_origin in {"manual", "system"}:
        return transaction
    for rule in rules:
        if rule.matches(transaction.description):
            return replace(
                transaction,
                category=rule.transaction_subcategory,
                expense_category=rule.expense_category,
                transaction_category=rule.transaction_category,
                transaction_subcategory=rule.transaction_subcategory,
                classification_origin="rule",
            )
    if transaction.classification_origin == "rule":
        return replace(
            transaction,
            category=None,
            expense_category=None,
            transaction_category=None,
            transaction_subcategory=None,
            classification_origin=None,
        )
    return transaction
