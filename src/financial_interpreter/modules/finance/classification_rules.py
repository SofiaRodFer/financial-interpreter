from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable
from uuid import uuid4

from financial_interpreter.modules.finance.domain import (
    Transaction,
    normalize_description,
)

MATCH_TYPES = {"equals", "contains", "starts_with", "ends_with"}


@dataclass(frozen=True)
class RuleCondition:
    match_type: str
    pattern: str

    def matches(self, description: str) -> bool:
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
        return self.match_type == "contains" and pattern in candidate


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
    conditions: tuple[RuleCondition, ...] = ()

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
        conditions: Iterable[RuleCondition] | None = None,
    ) -> "ClassificationRule":
        normalized_conditions = tuple(conditions or (RuleCondition(match_type, pattern.strip()),))
        primary = normalized_conditions[0]
        return cls(
            id=str(uuid4()),
            name=name.strip(),
            match_type=primary.match_type,
            pattern=primary.pattern.strip(),
            expense_category=expense_category,
            transaction_category=transaction_category,
            transaction_subcategory=transaction_subcategory,
            conditions=normalized_conditions,
        )

    def matches(self, description: str) -> bool:
        if not self.enabled:
            return False
        conditions = self.conditions or (RuleCondition(self.match_type, self.pattern),)
        return any(condition.matches(description) for condition in conditions)


@dataclass(frozen=True)
class ExclusionRule:
    id: str
    name: str
    match_type: str
    pattern: str
    enabled: bool = True
    conditions: tuple[RuleCondition, ...] = ()

    @classmethod
    def create(
        cls,
        *,
        name: str,
        match_type: str,
        pattern: str,
        conditions: Iterable[RuleCondition] | None = None,
    ) -> "ExclusionRule":
        normalized_conditions = tuple(conditions or (RuleCondition(match_type, pattern.strip()),))
        primary = normalized_conditions[0]
        return cls(
            id=str(uuid4()),
            name=name.strip(),
            match_type=primary.match_type,
            pattern=primary.pattern.strip(),
            conditions=normalized_conditions,
        )

    def matches(self, description: str) -> bool:
        if not self.enabled:
            return False
        conditions = self.conditions or (RuleCondition(self.match_type, self.pattern),)
        return any(condition.matches(description) for condition in conditions)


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


def apply_exclusion_rules(
    transaction: Transaction,
    rules: Iterable[ExclusionRule],
) -> Transaction:
    """Exclui automaticamente somente itens que ainda não receberam decisão manual/sistêmica."""
    if transaction.classification_origin in {"manual", "system"}:
        return transaction
    if any(rule.matches(transaction.description) for rule in rules):
        return replace(
            transaction,
            category=None,
            expense_category=None,
            transaction_category=None,
            transaction_subcategory=None,
            classification_origin="exclusion_rule",
            excluded=True,
            status="excluded",
        )
    if transaction.classification_origin == "exclusion_rule":
        return replace(
            transaction,
            category=None,
            expense_category=None,
            transaction_category=None,
            transaction_subcategory=None,
            classification_origin=None,
            excluded=False,
            status="pending",
        )
    return transaction
