import unittest
from datetime import date
from decimal import Decimal
from tempfile import TemporaryDirectory

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification_rules import (
    ExclusionRule,
    RuleCondition,
    apply_exclusion_rules,
)
from financial_interpreter.modules.finance.domain import Transaction


class ExclusionRuleTests(unittest.TestCase):
    def transaction(self, *, origin=None):
        return Transaction(
            id="transaction",
            source="fixture",
            account_id="account",
            occurred_on=date(2026, 9, 7),
            description="Aplicação RDB",
            amount=Decimal("-100"),
            classification_origin=origin,
        )

    def test_matching_rule_excludes_and_deleting_it_can_restore_the_transaction(self):
        rule = ExclusionRule.create(
            name="Aplicações",
            match_type="contains",
            pattern="aplicação",
        )
        excluded = apply_exclusion_rules(self.transaction(), [rule])
        self.assertTrue(excluded.excluded)
        self.assertEqual(excluded.status, "excluded")
        self.assertEqual(excluded.classification_origin, "exclusion_rule")

        restored = apply_exclusion_rules(excluded, [])
        self.assertFalse(restored.excluded)
        self.assertEqual(restored.status, "pending")
        self.assertIsNone(restored.classification_origin)

    def test_manual_and_system_decisions_are_not_overridden(self):
        rule = ExclusionRule.create(
            name="Aplicações",
            match_type="contains",
            pattern="aplicação",
        )
        self.assertFalse(apply_exclusion_rules(self.transaction(origin="manual"), [rule]).excluded)
        self.assertFalse(apply_exclusion_rules(self.transaction(origin="system"), [rule]).excluded)

    def test_rules_are_persisted_locally(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(f"{directory}/data.sqlite3")
            rule = ExclusionRule.create(
                name="PIX Saque Troco",
                match_type="contains",
                pattern="saque troco",
                conditions=(RuleCondition("contains", "saque troco"), RuleCondition("contains", "aplicação")),
            )
            store.save_exclusion_rule(rule)

            [saved] = store.list_exclusion_rules()
            self.assertEqual(saved.name, "PIX Saque Troco")
            self.assertEqual(len(saved.conditions), 2)


if __name__ == "__main__":
    unittest.main()
