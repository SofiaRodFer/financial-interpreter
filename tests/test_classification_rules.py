import unittest
from datetime import date
from decimal import Decimal

from financial_interpreter.modules.finance.classification_rules import (
    ClassificationRule,
    RuleCondition,
    apply_classification_rules,
)
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.normalization import normalize_transaction


class ClassificationRuleTests(unittest.TestCase):
    def make_rule(self, match_type: str = "contains", pattern: str = "Zaffari"):
        return ClassificationRule.create(
            name="Supermercado",
            match_type=match_type,
            pattern=pattern,
            expense_category="Despesas variáveis",
            transaction_category="Alimentação",
            transaction_subcategory="Supermercado",
        )

    def make_transaction(self, description: str, origin: str | None = None):
        return Transaction(
            id="tx-1",
            source="fixture",
            account_id="account-1",
            occurred_on=date(2026, 8, 30),
            description=description,
            amount=Decimal("-10"),
            classification_origin=origin,
        )

    def test_rule_matching_is_case_and_accent_insensitive(self):
        rule = self.make_rule(pattern="Café Zaffari")
        result = apply_classification_rules(
            self.make_transaction("Compra no CAFE ZAFFARI"),
            [rule],
        )
        self.assertEqual(result.classification_origin, "rule")
        self.assertEqual(result.transaction_subcategory, "Supermercado")
        self.assertTrue(result.exportable)

    def test_rule_supports_starts_with(self):
        rule = self.make_rule("starts_with", "Uber")
        self.assertTrue(rule.matches("UBER *TRIP 123"))
        self.assertFalse(rule.matches("Pagamento UBER"))

    def test_rule_matches_any_of_its_conditions(self):
        rule = ClassificationRule.create(
            name="Mercados",
            match_type="contains",
            pattern="Zaffari",
            conditions=(
                RuleCondition("contains", "Zaffari"),
                RuleCondition("contains", "Angeloni"),
            ),
            expense_category="Despesas variáveis",
            transaction_category="Alimentação",
            transaction_subcategory="Supermercado",
        )

        self.assertTrue(rule.matches("Compra no Angeloni"))
        self.assertTrue(rule.matches("Compra no Zaffari"))
        self.assertFalse(rule.matches("Compra na farmácia"))

    def test_rule_does_not_override_manual_classification(self):
        transaction = self.make_transaction("Zaffari", origin="manual")
        result = apply_classification_rules(transaction, [self.make_rule()])
        self.assertIs(result, transaction)

    def test_pluggy_category_is_only_a_source_suggestion(self):
        transaction = normalize_transaction(
            {
                "date": "2026-08-30",
                "description": "Zaffari",
                "amount": "10",
                "direction": "debit",
                "category": "Groceries",
            },
            source="pluggy_api",
            account_id="account-1",
        )
        self.assertEqual(transaction.source_category, "Groceries")
        self.assertIsNone(transaction.category)
        self.assertIsNone(transaction.classification_origin)
        self.assertFalse(transaction.exportable)


if __name__ == "__main__":
    unittest.main()
