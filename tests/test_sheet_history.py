import unittest
from decimal import Decimal

from financial_interpreter.connectors.sheet_history import (
    FormulaParseError,
    WorksheetGrid,
    parse_formula_components,
    parse_grid,
)


class SheetHistoryTests(unittest.TestCase):
    def test_splits_literal_additive_formula(self):
        self.assertEqual(
            parse_formula_components("=243+21,7"),
            (Decimal(243), Decimal("21.7")),
        )

    def test_splits_top_level_terms_and_evaluates_literal_arithmetic(self):
        self.assertEqual(
            parse_formula_components("=109+23.79+(244/3)"),
            (Decimal(109), Decimal("23.79"), Decimal(244) / Decimal(3)),
        )

    def test_rejects_references_and_functions(self):
        with self.assertRaises(FormulaParseError):
            parse_formula_components("='Salário'!B11")
        with self.assertRaises(FormulaParseError):
            parse_formula_components("=SUM(243;21,7)")

    def test_extracts_each_component_with_category_path_and_month(self):
        values = [["Mês", None, None, None, "Janeiro"], [None, "Variáveis", None, None, None], [None, None, "Habitação", None, None], [None, None, None, "Cachorro", 264.7]]
        formulas = [[None] * 5 for _ in values]
        formulas[3][4] = "=243+21.7"
        result = parse_grid(
            WorksheetGrid("Listas de itens", values, formulas, "sheet-1"),
            source_document_id="workbook-1",
            year=2026,
        )
        self.assertEqual([entry.amount for entry in result.entries], [Decimal(243), Decimal("21.7")])
        self.assertEqual(result.entries[0].expense_category, "Despesas variáveis")
        self.assertEqual(result.entries[0].transaction_category, "Habitação")
        self.assertEqual(result.entries[0].transaction_subcategory, "Cachorro")
        self.assertEqual(result.entries[0].period, "2026-01")
        self.assertEqual(result.entries[0].date_precision, "month")
        self.assertFalse(result.issues)

    def test_keeps_ambiguous_formula_as_issue(self):
        values = [["Mês", None, None, None, "Janeiro"], [None, "Fixas", "Habitação", "Aluguel", 543.31]]
        formulas = [[None] * 5 for _ in values]
        formulas[1][4] = "='Salário'!B11"
        result = parse_grid(
            WorksheetGrid("Listas de itens", values, formulas),
            source_document_id="workbook-1",
            year=2026,
        )
        self.assertFalse(result.entries)
        self.assertEqual(result.issues[0].source_cell, "E2")
