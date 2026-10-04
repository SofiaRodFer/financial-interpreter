import unittest
from datetime import date
from decimal import Decimal

from financial_interpreter.connectors.pluggy_api import PluggyApiConnector


class PluggyApiTests(unittest.TestCase):
    def test_maps_bank_transaction_using_exact_decimal_amount(self):
        record = PluggyApiConnector._transaction_record(
            {
                "id": "transaction-1",
                "date": "2026-08-21T12:30:00.000Z",
                "description": "Compra de alto valor",
                "amount": "8949.37",
                "type": "DEBIT",
                "currencyCode": "BRL",
            },
            "item-1",
            {"id": "account-1", "type": "BANK"},
            "BANK",
        )

        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["date"], date(2026, 8, 21).isoformat())
        self.assertEqual(record["amount"], "8949.37")
        self.assertEqual(record["direction"], "debit")
        self.assertEqual(record["source"], "pluggy_api")
        self.assertEqual(record["external_id"], "pluggy-api:transaction-1")

    def test_maps_credit_card_credit_as_positive_refund(self):
        record = PluggyApiConnector._transaction_record(
            {
                "id": "transaction-2",
                "date": "2026-08-22",
                "description": "Estorno",
                "amount": -20,
                "type": "CREDIT",
            },
            "item-1",
            {"id": "card-1", "type": "CREDIT"},
            "CREDIT",
        )

        self.assertEqual(record["amount"], "20")
        self.assertEqual(record["direction"], "credit")
        self.assertEqual(record["kind"], "card")

    def test_keeps_account_currency_conversion_for_international_transaction(self):
        record = PluggyApiConnector._transaction_record(
            {
                "id": "transaction-usd",
                "date": "2026-09-14T21:46:51-03:00",
                "description": "Compra em dólar",
                "amount": "2.20",
                "amountInAccountCurrency": "11.77",
                "type": "DEBIT",
                "currencyCode": "USD",
            },
            "item-1",
            {"id": "card-1", "type": "CREDIT", "currencyCode": "BRL"},
            "CREDIT",
        )

        assert record is not None
        self.assertEqual(record["amount_in_account_currency"], "11.77")
        self.assertEqual(record["account_currency"], "BRL")

    def test_next_cursor_keeps_only_query_parameters(self):
        params = PluggyApiConnector._next_params(
            "?accountId=account-1&after=cursor%2Bvalue",
            "account-1",
        )

        self.assertEqual(params, {"accountId": "account-1", "after": "cursor+value"})

    def test_converts_utc_timestamp_to_brazil_timezone_before_getting_date(self):
        self.assertEqual(
            PluggyApiConnector._date_value("2026-08-01T02:30:00.000Z"),
            "2026-07-31",
        )
        self.assertEqual(
            PluggyApiConnector._timestamp_value("2026-08-01T02:30:00.000Z"),
            "2026-07-31T23:30:00-03:00",
        )

    def test_ignores_invalid_transaction(self):
        self.assertIsNone(
            PluggyApiConnector._transaction_record(
                {"id": "transaction-3", "date": "not-a-date", "amount": Decimal("1")},
                "item-1",
                {"id": "account-1", "type": "BANK"},
                "BANK",
            )
        )

    def test_maps_investment_position_for_a_snapshot(self):
        record = PluggyApiConnector._investment_record(
            {
                "id": "investment-1",
                "name": "CDB PicPay",
                "balance": "10786.48",
                "currencyCode": "BRL",
                "type": "FIXED_INCOME",
                "subtype": "CDB",
                "amountOriginal": "10000",
                "amountProfit": "786.48",
                "dueDate": "2027-09-07T00:00:00.000Z",
                "gracePeriodDate": "2026-10-07T00:00:00.000Z",
                "issuer": "PicPay",
                "rate": 100,
                "rateType": "CDI",
                "lastMonthRate": 0.9,
                "updatedAt": "2026-09-07T12:00:00.000Z",
                "institution": {"name": "PicPay"},
            },
            "item-1",
        )

        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["investment_id"], "investment-1")
        self.assertEqual(record["balance"], "10786.48")
        self.assertEqual(record["type"], "FIXED_INCOME")
        self.assertEqual(record["institution"], "PicPay")
        self.assertEqual(record["due_date"], "2027-09-06T21:00:00-03:00")
        self.assertEqual(record["rate_type"], "CDI")
