import unittest

from financial_interpreter.connectors.meu_pluggy_collector import (
    MeuPluggyPageCollector,
    ParsedTable,
)


class MeuPluggyCollectorTests(unittest.TestCase):
    def test_extracts_a_transaction_from_a_visible_table(self):
        collector = MeuPluggyPageCollector()
        table = ParsedTable(
            headers=["Data", "Descrição", "Valor"],
            rows=[["28/08/2026", "Mercado Central", "R$ 120,00"]],
        )

        records = collector._records_from_table(table, "https://meu.pluggy.ai/cash")

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["date"], "2026-08-28")
        self.assertEqual(records[0]["description"], "Mercado Central")
        self.assertEqual(records[0]["amount"], "120.00")
        self.assertEqual(records[0]["direction"], "credit")

    def test_card_route_treats_positive_purchase_as_debit(self):
        collector = MeuPluggyPageCollector()
        table = ParsedTable(
            headers=["Data", "Estabelecimento", "Valor"],
            rows=[["28/08/2026", "Mercado Central", "120,00"]],
        )

        records = collector._records_from_table(table, "https://meu.pluggy.ai/credit-card")

        self.assertEqual(records[0]["direction"], "debit")
        self.assertEqual(records[0]["kind"], "card")

    def test_parses_pluggy_thousands_with_comma(self):
        collector = MeuPluggyPageCollector()
        table = ParsedTable(
            headers=["Data", "Estabelecimento", "Valor"],
            rows=[["21/08/2026", "Compra de alto valor", "R$ 8,949"]],
        )

        records = collector._records_from_table(table, "https://meu.pluggy.ai/cash")

        self.assertEqual(records[0]["amount"], "8949.00")
