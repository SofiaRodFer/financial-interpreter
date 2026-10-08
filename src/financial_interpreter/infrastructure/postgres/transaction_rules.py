"""PostgreSQL persistence for user-owned transaction rules."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.classification_rules import (
    ClassificationRule,
    ExclusionRule,
    RuleCondition,
)

from ...modules.finance.ports import (
    ClassificationRuleManagementRepository,
    ExclusionRuleManagementRepository,
    TransactionRuleRepository,
)
from .session import PostgresDatabase


class PostgresTransactionRuleRepository(
    TransactionRuleRepository,
    ClassificationRuleManagementRepository,
    ExclusionRuleManagementRepository,
):
    """Read and manage rules in the authenticated owner's RLS scope."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list_rules(self) -> list[ClassificationRule]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """
                SELECT id, name, match_type, pattern, expense_category,
                       transaction_category, transaction_subcategory, conditions_json,
                       enabled
                FROM finance.classification_rules
                WHERE owner_id = %s
                ORDER BY created_at, id
                """,
                (self._owner_id,),
            ).fetchall()
        return [self._classification_rule_from_row(row) for row in rows]

    def save_rule(self, rule: ClassificationRule) -> None:
        conditions_json = json.dumps(
            [self._condition_to_json(condition) for condition in rule.conditions],
            ensure_ascii=False,
        )
        with self._database.owner_transaction(self._owner_id) as connection:
            connection.execute(
                """
                INSERT INTO finance.classification_rules (
                    owner_id, id, name, match_type, pattern, expense_category,
                    transaction_category, transaction_subcategory, conditions_json,
                    enabled, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s,
                    to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US')
                )
                ON CONFLICT (owner_id, id) DO UPDATE SET
                    name = EXCLUDED.name,
                    match_type = EXCLUDED.match_type,
                    pattern = EXCLUDED.pattern,
                    expense_category = EXCLUDED.expense_category,
                    transaction_category = EXCLUDED.transaction_category,
                    transaction_subcategory = EXCLUDED.transaction_subcategory,
                    conditions_json = EXCLUDED.conditions_json,
                    enabled = EXCLUDED.enabled
                """,
                (
                    self._owner_id,
                    rule.id,
                    rule.name,
                    rule.match_type,
                    rule.pattern,
                    rule.expense_category,
                    rule.transaction_category,
                    rule.transaction_subcategory,
                    conditions_json,
                    rule.enabled,
                ),
            )

    def delete_rule(self, rule_id: str) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            result = connection.execute(
                "DELETE FROM finance.classification_rules "
                "WHERE owner_id = %s AND id = %s",
                (self._owner_id, rule_id),
            )
        return result.rowcount > 0

    def list_exclusion_rules(self) -> list[ExclusionRule]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """
                SELECT id, name, match_type, pattern, conditions_json, enabled
                FROM finance.exclusion_rules
                WHERE owner_id = %s
                ORDER BY created_at, id
                """,
                (self._owner_id,),
            ).fetchall()
        return [self._exclusion_rule_from_row(row) for row in rows]

    def save_exclusion_rule(self, rule: ExclusionRule) -> None:
        conditions_json = json.dumps(
            [self._condition_to_json(condition) for condition in rule.conditions],
            ensure_ascii=False,
        )
        with self._database.owner_transaction(self._owner_id) as connection:
            connection.execute(
                """
                INSERT INTO finance.exclusion_rules (
                    owner_id, id, name, match_type, pattern, conditions_json,
                    enabled, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s::jsonb, %s,
                    to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US')
                )
                ON CONFLICT (owner_id, id) DO UPDATE SET
                    name = EXCLUDED.name,
                    match_type = EXCLUDED.match_type,
                    pattern = EXCLUDED.pattern,
                    conditions_json = EXCLUDED.conditions_json,
                    enabled = EXCLUDED.enabled
                """,
                (
                    self._owner_id,
                    rule.id,
                    rule.name,
                    rule.match_type,
                    rule.pattern,
                    conditions_json,
                    rule.enabled,
                ),
            )

    def delete_exclusion_rule(self, rule_id: str) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            result = connection.execute(
                "DELETE FROM finance.exclusion_rules WHERE owner_id = %s AND id = %s",
                (self._owner_id, rule_id),
            )
        return result.rowcount > 0

    @staticmethod
    def _conditions_from_json(value: Any) -> tuple[RuleCondition, ...]:
        if value is None:
            return ()
        items = json.loads(value) if isinstance(value, str) else value
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            return ()
        return tuple(
            RuleCondition(str(item["match_type"]), str(item["pattern"]))
            for item in items
            if isinstance(item, dict) and item.get("match_type") and item.get("pattern")
        )

    @staticmethod
    def _condition_to_json(condition: RuleCondition) -> dict[str, str]:
        return {"match_type": condition.match_type, "pattern": condition.pattern}

    @classmethod
    def _classification_rule_from_row(cls, row: Sequence[Any]) -> ClassificationRule:
        (
            rule_id,
            name,
            match_type,
            pattern,
            expense_category,
            transaction_category,
            transaction_subcategory,
            conditions_json,
            enabled,
        ) = row
        return ClassificationRule(
            id=str(rule_id),
            name=str(name),
            match_type=str(match_type),
            pattern=str(pattern),
            expense_category=str(expense_category),
            transaction_category=str(transaction_category),
            transaction_subcategory=str(transaction_subcategory),
            conditions=cls._conditions_from_json(conditions_json),
            enabled=bool(enabled),
        )

    @classmethod
    def _exclusion_rule_from_row(cls, row: Sequence[Any]) -> ExclusionRule:
        rule_id, name, match_type, pattern, conditions_json, enabled = row
        return ExclusionRule(
            id=str(rule_id),
            name=str(name),
            match_type=str(match_type),
            pattern=str(pattern),
            conditions=cls._conditions_from_json(conditions_json),
            enabled=bool(enabled),
        )
