import hashlib
import sqlite3
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from financial_interpreter.connectors.bradesco import BradescoPDFParser
from financial_interpreter.connectors.csv_import import parse_csv_text
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import (
    SplitPart,
    Transaction,
    join_transactions,
    split_transaction,
)
from financial_interpreter.modules.finance.normalization import normalize_transaction


class ImportIdempotenceTests(unittest.TestCase):
    def bradesco(self, line="05/06 LOJA SAO PAULO(03/05) 120,00", *, year=2026):
        text = f"Data Descrição Valor R$\nNacionais em Reais (R$)\n{line}\nLançamentos Total\n"
        record = BradescoPDFParser().parse_text(text, source_name="fatura-2026.pdf", page_number=1, year=year)[0]
        return normalize_transaction(record, source="bradesco_pdf", account_id="bradesco-card")

    def legacy(self, transaction):
        raw = dict(transaction.raw)
        for key in ("purchase_date", "installment_number", "total_installments"):
            raw.pop(key, None)
        raw["raw"] = {key: value for key, value in raw["raw"].items() if key not in {"purchase_date", "installment_month_offset"}}
        raw["date"] = transaction.purchase_date
        return replace(transaction, occurred_on=date.fromisoformat(transaction.purchase_date),
                       occurred_at=transaction.purchase_date, purchase_date=None,
                       installment_number=None, total_installments=None, raw=raw)

    def test_bradesco_installments_follow_requested_month_offset_and_keep_purchase_date(self):
        samples = [
            ("30/06 AMAZONMKTPLC*FIDCOMERC SAO PAULO(03/04) 202,60", "2026-09-30", 3, 4),
            ("02/07 AMAZON BR SAO PAULO(03/03) 47,40", "2026-10-02", 3, 3),
            ("12/07 AMAZONMKTPLC*TUDODEBIC SAO PAULO(03/03) 96,60", "2026-10-12", 3, 3),
            ("27/07 AMAZON BR SAO PAULO(02/02) 39,49", "2026-09-27", 2, 2),
            ("29/08 AMAZON BR SAO PAULO BRA 91,50", "2026-08-29", None, None),
            ("05/06 LOJA 03/05 120,00", "2026-09-05", 3, 5),
            ("05/06 LOJA (01/05) 120,00", "2026-07-05", 1, 5),
        ]
        for line, expected, current, total in samples:
            with self.subTest(line=line):
                item = self.bradesco(line)
                self.assertEqual(item.occurred_on.isoformat(), expected)
                self.assertEqual(item.occurred_at, expected)
                self.assertEqual(item.purchase_date, f"2026-{line[3:5]}-{line[:2]}")
                self.assertEqual((item.installment_number, item.total_installments), (current, total))
                expected_id = hashlib.sha256(f"fatura-2026.pdf|1|2|{line}".encode()).hexdigest()
                self.assertEqual(item.external_id, expected_id)

    def test_bradesco_installment_month_arithmetic_handles_year_and_short_months(self):
        for line, year, expected in [
            ("31/12 LOJA(01/05) 120,00", 2026, "2027-01-31"),
            ("31/01 LOJA(01/05) 120,00", 2026, "2026-02-28"),
            ("30/11 LOJA(03/05) 120,00", 2023, "2024-02-29"),
            ("31/12/2025 LOJA(03/05) 120,00", 2026, "2026-03-31"),
        ]:
            with self.subTest(line=line):
                self.assertEqual(self.bradesco(line, year=year).occurred_on.isoformat(), expected)

    def test_bradesco_invalid_installment_markers_do_not_shift_dates(self):
        for marker in ("(00/05)", "(06/05)", "(03/00)", "(00/00)"):
            with self.subTest(marker=marker):
                item = self.bradesco(f"05/06 LOJA{marker} 120,00")
                self.assertEqual(item.occurred_on, date(2026, 6, 5))
                self.assertIsNone(item.installment_number)

    def test_bradesco_reimport_corrects_legacy_date_preserves_decisions_and_backs_up(self):
        fresh = self.bradesco()
        legacy = replace(self.legacy(fresh), id="original-id", classification_origin="manual",
                         category="Compras gerais", expense_category="Despesas adicionais",
                         transaction_category="Outros", transaction_subcategory="Compras gerais",
                         excluded=True, status="excluded", exported_at="2026-10-01T00:00:00Z", export_hash="old-hash")
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert(legacy)
            store.set_tags(legacy.id, ["minha-tag"])
            summary = store.import_bradesco_transactions([fresh])
            self.assertEqual((summary["inserted"], summary["updated"], summary["corrected_dates"]), (0, 1, 1))
            self.assertEqual(len(store.list()), 1)
            result = store.get(legacy.id)
            for name in ("id", "source_key", "classification_origin", "category", "expense_category",
                         "transaction_category", "transaction_subcategory", "excluded", "status",
                         "exported_at", "export_hash"):
                self.assertEqual(getattr(result, name), getattr(legacy, name))
            self.assertEqual(result.occurred_on, date(2026, 9, 5))
            self.assertEqual(result.purchase_date, "2026-06-05")
            self.assertEqual(store.list_tags(legacy.id), ["minha-tag"])
            with sqlite3.connect(summary["backup_path"]) as connection:
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("SELECT occurred_on FROM transactions WHERE id=?", (legacy.id,)).fetchone()[0], "2026-06-05")
            with patch.object(store, "create_backup", wraps=store.create_backup) as backup:
                repeated = store.import_bradesco_transactions([self.bradesco()])
                self.assertEqual((repeated["updated"], repeated["unchanged"], repeated["corrected_dates"]), (0, 1, 0))
                backup.assert_not_called()
            self.assertEqual(store.get(legacy.id).occurred_on, date(2026, 9, 5))

    def test_bradesco_distinct_installments_do_not_merge_and_repeated_batch_is_idempotent(self):
        items = [self.bradesco(f"05/06 LOJA({number:02}/05) 120,00") for number in (1, 2, 3)]
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            self.assertEqual(store.import_bradesco_transactions([*items, items[0]])["inserted"], 3)
            self.assertEqual(store.import_bradesco_transactions(items)["unchanged"], 3)
            self.assertEqual({item.occurred_on for item in store.list()}, {date(2026, month, 5) for month in (7, 8, 9)})

    def test_bradesco_backup_failure_stops_reimport_before_any_changes(self):
        fresh = self.bradesco()
        legacy = self.legacy(fresh)
        other = self.bradesco("08/06 OUTRA LOJA(03/05) 40,00")
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert(legacy)
            with patch.object(store, "create_backup", side_effect=OSError("Sem espaço para backup")):
                with self.assertRaisesRegex(OSError, "Sem espaço"):
                    store.import_bradesco_transactions([other, fresh])
            self.assertEqual(store.list(), [legacy])

    def test_bradesco_reimport_updates_nested_join_and_split_dates_without_reviving_originals(self):
        fresh = self.bradesco()
        original = self.legacy(fresh)
        second = replace(self.legacy(self.bradesco("08/06 LOJA B(03/05) 40,00")), id="second")
        joined, originals = join_transactions([original, second], description="Juntas")
        split, parts = split_transaction(joined, [SplitPart("Parte A", Decimal(-60)), SplitPart("Parte B", Decimal(-100))])
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert_many([*originals, split, *parts])
            result = store.import_bradesco_transactions([fresh, self.bradesco("08/06 LOJA B(03/05) 40,00")])
            self.assertEqual(result["corrected_dates"], 2)
            self.assertEqual(result["related_updated"], 3)
            for item in [split, *parts]:
                fixed = store.get(item.id)
                self.assertEqual(fixed.occurred_on, date(2026, 9, 5))
                self.assertEqual(fixed.purchase_date, "2026-06-05")
            for item in originals:
                fixed = store.get(item.id)
                self.assertTrue(fixed.excluded)
                self.assertEqual(fixed.status, "consolidated")
                self.assertEqual(fixed.parent_id, joined.id)
            self.assertTrue(store.get(joined.id).excluded)
            self.assertEqual(store.get(joined.id).status, "split")

    def test_csv_reprocessing_does_not_duplicate_transactions(self):
        parsed = parse_csv_text("date,description,amount\n2026-08-31,Mercado,-42.50\n")
        transactions = [
            normalize_transaction(record, source="csv", account_id=record["account_id"])
            for record in parsed.records
        ]
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert_many(transactions)
            store.upsert_many(transactions)
            self.assertEqual(len(store.list()), 1)

    def test_bradesco_reprocessing_keeps_the_same_source_key(self):
        text = """Fatura\nData Descrição Valor R$\nNacionais em Reais (R$)\n05/08 MERCADO EXEMPLO 120,00\nLançamentos Total\n"""
        records = BradescoPDFParser().parse_text(
            text,
            source_name="fatura-2026.pdf",
            page_number=1,
            year=2026,
        )
        transactions = [
            normalize_transaction(
                record, source="bradesco_pdf", account_id="bradesco-card"
            )
            for record in records
        ]
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert_many(transactions)
            store.upsert_many(transactions)
            self.assertEqual(len(store.list()), 1)


class ImportFixtureSanityTests(unittest.TestCase):
    def test_transaction_fixture_has_expected_money_precision(self):
        item = Transaction(
            id="fixture",
            source="fixture",
            account_id="account",
            occurred_on=date(2026, 8, 31),
            description="Precisão",
            amount=Decimal("21.7"),
        )
        self.assertEqual(item.amount, Decimal("21.70"))


if __name__ == "__main__":
    unittest.main()
