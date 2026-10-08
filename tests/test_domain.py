import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from financial_interpreter.connectors.bradesco import (
    BradescoPDFError,
    BradescoPDFParser,
)
from financial_interpreter.modules.finance.domain import (
    SplitPart,
    Transaction,
    join_transactions,
    split_transaction,
)
from financial_interpreter.modules.finance.normalization import (
    AUTO_TRANSFER_CATEGORY,
    AUTO_TRANSFER_PATH,
    normalize_transaction,
    parse_date,
    parse_money,
)


def transaction(description: str, amount: str, account: str = "account") -> Transaction:
    return Transaction(
        id=description,
        source="test",
        account_id=account,
        occurred_on=date(2026, 8, 29),
        description=description,
        amount=Decimal(amount),
    )


class DomainTests(unittest.TestCase):
    def test_join_preserves_all_temporal_fields_from_oldest_same_day_original(self):
        early = replace(transaction("Primeira", "-100"), occurred_at="2026-08-29T08:15:00-03:00",
                        purchase_date="2026-08-28", source_created_at="2026-08-29T12:00:00Z",
                        source_updated_at="2026-08-30T12:00:00Z")
        late = replace(transaction("Segunda", "20"), occurred_at="2026-08-29T13:00:00Z")
        joined, _ = join_transactions([late, early], description="Juntas")
        for name in ("occurred_on", "occurred_at", "purchase_date", "source_created_at", "source_updated_at"):
            self.assertEqual(getattr(joined, name), getattr(early, name))
        _, parts = split_transaction(joined, [SplitPart("Um", Decimal("-30")), SplitPart("Dois", Decimal("-50"))])
        for part in parts:
            self.assertEqual(part.occurred_at, early.occurred_at)
            self.assertEqual(part.purchase_date, early.purchase_date)

    def test_join_does_not_borrow_time_from_later_dated_original(self):
        early = replace(transaction("Sem horário", "-100"), occurred_on=date(2026, 8, 28))
        late = replace(transaction("Com horário", "20"), occurred_at="2026-08-29T08:00:00-03:00")
        joined, _ = join_transactions([late, early], description="Juntas")
        self.assertEqual(joined.occurred_on, early.occurred_on)
        self.assertIsNone(joined.occurred_at)

    def test_bradesco_parser_reads_only_transaction_table(self):
        text = """Fatura mensal\nResumo da fatura (+) Compras/Débitos R$ 999,99\nData Descrição Valor R$\nNacionais em Reais (R$)\n05/08 MERCADO EXEMPLO SAO PAULO 120,00\nLançamentos Total parcelado para as próximas faturas\n"""
        records = BradescoPDFParser().parse_text(text, source_name="fatura.pdf", page_number=2, year=2026)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["description"], "MERCADO EXEMPLO SAO PAULO")
        self.assertEqual(records[0]["amount"], "-120.00")

    def test_parse_brazilian_money(self):
        self.assertEqual(parse_money("R$ 1.234,56"), Decimal("1234.56"))
        self.assertEqual(parse_money("R$ 8.949"), Decimal("8949.00"))
        self.assertEqual(parse_money("R$ 8,949"), Decimal("8949.00"))
        self.assertEqual(parse_money("-120,00"), Decimal("-120.00"))

    def test_parse_date_converts_utc_timestamp_to_brazil_timezone(self):
        self.assertEqual(parse_date("2026-08-01T02:30:00.000Z"), date(2026, 7, 31))


    def test_normalization_applies_direction_sign(self):
        result = normalize_transaction(
            {"date": "29/08/2026", "description": "Pizza", "amount": "120,00", "direction": "debit"},
            source="fixture",
            account_id="card",
        )
        self.assertEqual(result.amount, Decimal("-120.00"))
        self.assertEqual(result.direction, "debit")

    def test_normalization_preserves_original_foreign_value_and_uses_account_currency(self):
        result = normalize_transaction(
            {
                "date": "14/09/2026",
                "description": "Compra internacional",
                "amount": "2.20",
                "direction": "debit",
                "currency": "USD",
                "amount_in_account_currency": "11.77",
                "account_currency": "BRL",
            },
            source="pluggy_api",
            account_id="card",
        )

        self.assertEqual(result.amount, Decimal("-11.77"))
        self.assertEqual(result.currency, "BRL")
        self.assertEqual(result.original_amount, Decimal("-2.20"))
        self.assertEqual(result.original_currency, "USD")

    def test_normalization_marks_bill_payments_as_non_exportable_transfers(self):
        result = normalize_transaction(
            {
                "date": "21/08/2026",
                "description": "Pagamento de fatura do cartão",
                "amount": "1.200,00",
                "direction": "debit",
            },
            source="fixture",
            account_id="account",
        )
        self.assertEqual(result.category, AUTO_TRANSFER_CATEGORY)
        self.assertEqual(
            (result.expense_category, result.transaction_category, result.transaction_subcategory),
            AUTO_TRANSFER_PATH,
        )
        self.assertTrue(result.excluded)
        self.assertEqual(result.status, "excluded")
        self.assertFalse(result.exportable)

    def test_normalization_marks_pluggy_credit_card_payment_as_transfer(self):
        result = normalize_transaction(
            {
                "date": "05/08/2026",
                "description": "Pagamento recebido",
                "amount": "5.232,28",
                "direction": "credit",
                "category": "Credit card payment",
            },
            source="pluggy_api",
            account_id="credit-card",
        )

        self.assertEqual(result.category, AUTO_TRANSFER_CATEGORY)
        self.assertTrue(result.excluded)
        self.assertEqual(result.status, "excluded")

    def test_normalization_marks_transactions_to_self_as_non_exportable_transfers(self):
        result = normalize_transaction(
            {
                "date": "21/08/2026",
                "description": "PIX enviado para Sofia Rodrigues Ferreira",
                "amount": "50,00",
                "direction": "debit",
            },
            source="fixture",
            account_id="account",
        )
        self.assertEqual(result.category, AUTO_TRANSFER_CATEGORY)
        self.assertEqual(
            (result.expense_category, result.transaction_category, result.transaction_subcategory),
            AUTO_TRANSFER_PATH,
        )
        self.assertTrue(result.excluded)
        self.assertEqual(result.status, "excluded")
        self.assertFalse(result.exportable)

    def test_normalization_marks_pluggy_same_person_transfer_as_autotransfer(self):
        result = normalize_transaction(
            {
                "date": "10/06/2026",
                "description": "PIX recebido",
                "amount": "100,00",
                "direction": "credit",
                "category": "Same person transfer",
            },
            source="pluggy_api",
            account_id="picpay",
        )

        self.assertEqual(result.category, AUTO_TRANSFER_CATEGORY)
        self.assertEqual(
            (result.expense_category, result.transaction_category, result.transaction_subcategory),
            AUTO_TRANSFER_PATH,
        )
        self.assertEqual(result.classification_origin, "system")
        self.assertTrue(result.excluded)
        self.assertEqual(result.status, "excluded")

    def test_bradesco_parser_requires_and_uses_password_for_encrypted_pdf(self):
        from pypdf import PdfWriter

        with TemporaryDirectory() as directory:
            path = Path(directory) / "fatura-protegida.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            writer.encrypt("senha-da-fatura")
            with path.open("wb") as output:
                writer.write(output)

            with self.assertRaisesRegex(BradescoPDFError, "protegido por senha"):
                BradescoPDFParser().parse(path)
            with self.assertRaisesRegex(BradescoPDFError, "incorreta"):
                BradescoPDFParser().parse(path, password="senha-incorreta")
            self.assertEqual(
                BradescoPDFParser().parse(path, password="senha-da-fatura"),
                [],
            )


    def test_join_transactions_calculates_net_value_and_hides_children(self):
        pizza = transaction("Pizza", "-120")
        refund_one = transaction("Reembolso 1", "20")
        refund_two = transaction("Reembolso 2", "20")
        refund_three = transaction("Reembolso 3", "20")

        consolidated, children = join_transactions(
            [pizza, refund_one, refund_two, refund_three],
            description="Pizza com reembolsos",
            category="Alimentação",
        )

        self.assertEqual(consolidated.amount, Decimal("-60.00"))
        self.assertEqual(consolidated.kind, "consolidated")
        self.assertTrue(all(item.excluded for item in children))
        self.assertTrue(all(item.parent_id == consolidated.id for item in children))

    def test_join_rejects_excluded_or_repeated_transactions(self):
        first = replace(transaction("Compra", "-100"), excluded=True)
        second = transaction("Reembolso", "20")
        with self.assertRaisesRegex(ValueError, "desconsideradas"):
            join_transactions([first, second], description="Líquido")
        with self.assertRaisesRegex(ValueError, "mais de uma vez"):
            join_transactions([second, second], description="Duplicada")

    def test_join_transactions_with_different_reporting_currencies_uses_declared_reference(self):
        dollar = replace(transaction("Compra internacional", "-2.20"), currency="USD")
        fee = transaction("IOF", "-0.41")

        consolidated, _ = join_transactions(
            [dollar, fee],
            description="Compra internacional com IOF",
            reporting_amount="-12.18",
            reporting_currency="BRL",
        )

        self.assertEqual(consolidated.amount, Decimal("-12.18"))
        self.assertEqual(consolidated.currency, "BRL")
        self.assertEqual(consolidated.raw["currency_breakdown"][0]["currency"], "USD")


    def test_split_transaction_requires_exact_total(self):
        original = transaction("Landlord", "-1200")
        updated, children = split_transaction(
            original,
            [
                SplitPart("Aluguel", "-900", "Moradia"),
                SplitPart("Água", "-150", "Moradia"),
                SplitPart("Gás", "-150", "Moradia"),
            ],
        )
        self.assertTrue(updated.excluded)
        self.assertEqual(updated.status, "split")
        self.assertEqual(sum((child.amount for child in children), Decimal("0")), Decimal("-1200.00"))

        with self.assertRaises(ValueError):
            split_transaction(original, [SplitPart("Aluguel", "-1000"), SplitPart("Água", "-100")])
