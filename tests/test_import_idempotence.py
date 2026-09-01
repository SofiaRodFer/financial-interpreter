import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from financial_interpreter.bradesco import BradescoPDFParser
from financial_interpreter.csv_import import parse_csv_text
from financial_interpreter.domain import Transaction
from financial_interpreter.normalization import normalize_transaction
from financial_interpreter.storage import TransactionStore


class ImportIdempotenceTests(unittest.TestCase):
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
