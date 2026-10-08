from __future__ import annotations

from dataclasses import dataclass

from financial_interpreter.modules.finance.classification_rules import (
    MATCH_TYPES,
    ExclusionRule,
    RuleCondition,
)

from .ports import ExclusionRuleManagementRepository
from .rule_reapplication import TransactionRuleReapplicationService


class ExclusionRuleNotFound(LookupError):
    """The requested exclusion rule does not exist."""


class InvalidExclusionRule(ValueError):
    """The exclusion rule fields do not satisfy the existing finance contract."""


@dataclass(frozen=True)
class ExclusionRuleChange:
    rule: ExclusionRule
    affected: int


class ExclusionRuleManagementService:
    """Creates, edits, and removes exclusion rules, then reapplies decisions."""

    def __init__(
        self,
        repository: ExclusionRuleManagementRepository,
        reapplication: TransactionRuleReapplicationService,
    ) -> None:
        self.repository = repository
        self.reapplication = reapplication

    def list(self) -> list[ExclusionRule]:
        return self.repository.list_exclusion_rules()

    def get(self, rule_id: str) -> ExclusionRule | None:
        return next((rule for rule in self.list() if rule.id == rule_id), None)

    def create(
        self,
        *,
        name: str,
        conditions: tuple[RuleCondition, ...],
    ) -> ExclusionRuleChange:
        normalized_name, normalized_conditions = self._validate(name, conditions)
        rule = ExclusionRule.create(
            name=normalized_name,
            match_type=normalized_conditions[0].match_type,
            pattern=normalized_conditions[0].pattern,
            conditions=normalized_conditions,
        )
        self.repository.save_exclusion_rule(rule)
        return ExclusionRuleChange(rule, self.reapplication.reapply_all())

    def update(
        self,
        previous: ExclusionRule,
        *,
        name: str,
        conditions: tuple[RuleCondition, ...],
    ) -> ExclusionRuleChange:
        normalized_name, normalized_conditions = self._validate(name, conditions)
        rule = ExclusionRule(
            id=previous.id,
            name=normalized_name,
            match_type=normalized_conditions[0].match_type,
            pattern=normalized_conditions[0].pattern,
            enabled=previous.enabled,
            conditions=normalized_conditions,
        )
        self.repository.save_exclusion_rule(rule)
        return ExclusionRuleChange(rule, self.reapplication.reapply_all())

    def delete(self, rule_id: str) -> int:
        if not self.repository.delete_exclusion_rule(rule_id):
            raise ExclusionRuleNotFound(rule_id)
        return self.reapplication.reapply_all()

    @staticmethod
    def _validate(
        name: str,
        conditions: tuple[RuleCondition, ...],
    ) -> tuple[str, tuple[RuleCondition, ...]]:
        normalized_name = name.strip()
        if not normalized_name:
            raise InvalidExclusionRule("Informe o nome da regra")
        if not conditions:
            raise InvalidExclusionRule("Adicione ao menos uma condição válida")
        normalized_conditions = tuple(
            RuleCondition(item.match_type, item.pattern.strip()) for item in conditions
        )
        if any(
            item.match_type not in MATCH_TYPES or not item.pattern
            for item in normalized_conditions
        ):
            raise InvalidExclusionRule("Adicione ao menos uma condição válida")
        return normalized_name, normalized_conditions
