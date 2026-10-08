import unittest
from datetime import date
from decimal import Decimal

from financial_interpreter.connectors.sheet_history import (
    HistoricalEntry,
    HistoryParseResult,
)
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.reconciliation import reconcile_history


def history_entry(
    amount: str,
    *,
    component_index: int = 0,
    formula: str | None = None,
    effective: str | None = None,
) -> HistoricalEntry:
    return HistoricalEntry(
        source_document_id="workbook-1",
        source_sheet_id="sheet-1",
        source_sheet_name="Listas de itens",
        source_cell="E47",
        period="2026-01",
        date_precision="month",
        expense_category="Despesas variáveis",
        transaction_category="Habitação",
        transaction_subcategory="Cachorro",
        component_index=component_index,
        amount=Decimal(amount),
        formula=formula,
        effective_cell_value=Decimal(effective or amount),
    )


def transaction(
    transaction_id: str,
    amount: str,
    *,
    classified: bool = False,
    subcategory: str = "Cachorro",
) -> Transaction:
    return Transaction(
        id=transaction_id,
        source="pluggy_api",
        account_id="account-1",
        occurred_on=date(2026, 1, 15),
        description=f"Compra {transaction_id}",
        amount=Decimal(amount),
        expense_category="Despesas variáveis" if classified else None,
        transaction_category="Habitação" if classified else None,
        transaction_subcategory=subcategory if classified else None,
        classification_origin="manual" if classified else None,
    )


class SheetReconciliationTests(unittest.TestCase):
    def test_matches_formula_components_and_marks_existing_classification(self):
        history = HistoryParseResult(
            (
                history_entry("100", formula="=100+20", effective="120"),
                history_entry("20", component_index=1, formula="=100+20", effective="120"),
            ),
            (),
        )
        result = reconcile_history(
            history,
            [transaction("dog-food", "-100", classified=True), transaction("vet", "-20", classified=True)],
        )

        self.assertEqual(result["summary"]["matched"], 1)
        self.assertEqual(result["summary"]["matched_transactions"], 2)
        self.assertTrue(result["items"][0]["already_classified"])
        self.assertEqual(result["items"][0]["confidence"], "high")

    def test_finds_combination_for_a_static_aggregate(self):
        history = HistoryParseResult((history_entry("120"),), ())
        result = reconcile_history(
            history,
            [transaction("first", "-70"), transaction("second", "-50"), transaction("other", "-15")],
        )

        self.assertEqual(result["items"][0]["status"], "matched")
        self.assertEqual(
            {item["id"] for item in result["items"][0]["transactions"]},
            {"first", "second"},
        )
        self.assertEqual(result["items"][0]["match_method"], "total")

    def test_reports_ambiguous_equal_amounts(self):
        history = HistoryParseResult((history_entry("20", formula="=20"),), ())
        result = reconcile_history(
            history,
            [transaction("first", "-20"), transaction("second", "-20")],
        )

        self.assertEqual(result["items"][0]["status"], "ambiguous")
        self.assertEqual(len(result["items"][0]["alternatives"]), 2)

    def test_rejects_a_conflicting_local_classification(self):
        history = HistoryParseResult((history_entry("20", formula="=20"),), ())
        result = reconcile_history(
            history,
            [transaction("wrong", "-20", classified=True, subcategory="Água")],
        )

        self.assertEqual(result["items"][0]["status"], "unmatched")
        self.assertEqual(result["items"][0]["candidate_count"], 0)


if __name__ == "__main__":
    unittest.main()
