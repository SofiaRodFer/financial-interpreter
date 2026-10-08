from __future__ import annotations

from dataclasses import dataclass

from financial_interpreter.modules.finance.classification_rules import (
    MATCH_TYPES,
    ClassificationRule,
    RuleCondition,
)

from .classification import InvalidClassificationPath
from .ports import ClassificationRuleManagementRepository
from .rule_reapplication import TransactionRuleReapplicationService


class ClassificationRuleNotFound(LookupError):
    """The requested classification rule does not exist."""


class InvalidClassificationRule(ValueError):
    """The rule fields do not satisfy the existing finance contract."""


@dataclass(frozen=True)
class ClassificationRuleChange:
    rule: ClassificationRule
    affected: int
    created: bool | None = None


class ClassificationRuleManagementService:
    """Creates, edits, and removes rules, then reapplies their decisions."""

    def __init__(
        self,
        repository: ClassificationRuleManagementRepository,
        category_catalog: dict[str, dict[str, list[str]]],
        reapplication: TransactionRuleReapplicationService,
    ) -> None:
        self.repository = repository
        self.category_catalog = category_catalog
        self.reapplication = reapplication

    def list(self) -> list[ClassificationRule]:
        return self.repository.list_rules()

    def get(self, rule_id: str) -> ClassificationRule | None:
        return next((rule for rule in self.list() if rule.id == rule_id), None)

    def create(
        self,
        *,
        name: str,
        conditions: tuple[RuleCondition, ...],
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> ClassificationRuleChange:
        normalized_name = self._validate(
            name,
            conditions,
            expense_category,
            transaction_category,
            transaction_subcategory,
        )
        existing = next(
            (
                rule
                for rule in self.repository.list_rules()
                if rule.enabled
                and rule.conditions == conditions
                and rule.expense_category == expense_category
                and rule.transaction_category == transaction_category
                and rule.transaction_subcategory == transaction_subcategory
            ),
            None,
        )
        if existing is not None:
            return ClassificationRuleChange(
                existing,
                self.reapplication.reapply_all(),
                created=False,
            )
        rule = ClassificationRule.create(
            name=normalized_name,
            match_type=conditions[0].match_type,
            pattern=conditions[0].pattern,
            expense_category=expense_category,
            transaction_category=transaction_category,
            transaction_subcategory=transaction_subcategory,
            conditions=conditions,
        )
        self.repository.save_rule(rule)
        return ClassificationRuleChange(
            rule,
            self.reapplication.reapply_all(),
            created=True,
        )

    def update(
        self,
        previous: ClassificationRule,
        *,
        name: str,
        conditions: tuple[RuleCondition, ...],
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> ClassificationRuleChange:
        normalized_name = self._validate(
            name,
            conditions,
            expense_category,
            transaction_category,
            transaction_subcategory,
        )
        rule = ClassificationRule(
            id=previous.id,
            name=normalized_name,
            match_type=conditions[0].match_type,
            pattern=conditions[0].pattern,
            expense_category=expense_category,
            transaction_category=transaction_category,
            transaction_subcategory=transaction_subcategory,
            enabled=previous.enabled,
            conditions=conditions,
        )
        self.repository.save_rule(rule)
        return ClassificationRuleChange(rule, self.reapplication.reapply_all())

    def delete(self, rule_id: str) -> int:
        if not self.repository.delete_rule(rule_id):
            raise ClassificationRuleNotFound(rule_id)
        return self.reapplication.reapply_all()

    def _validate(
        self,
        name: str,
        conditions: tuple[RuleCondition, ...],
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> str:
        normalized_name = name.strip()
        if not normalized_name:
            raise InvalidClassificationRule("Informe o nome da regra")
        if not conditions:
            raise InvalidClassificationRule("Informe ao menos uma condição da regra")
        if any(
            item.match_type not in MATCH_TYPES or not item.pattern.strip()
            for item in conditions
        ):
            raise InvalidClassificationRule("Tipo de correspondência inválido")
        subcategories = self.category_catalog.get(expense_category, {}).get(
            transaction_category
        )
        if subcategories is None or transaction_subcategory not in subcategories:
            raise InvalidClassificationPath("Classificação fora do catálogo")
        return normalized_name
