import unittest

from financial_interpreter.connectors.csv_import import parse_csv_text


class CSVImportTests(unittest.TestCase):
    def test_brazilian_csv_is_normalized_and_repeated_rows_are_stable(self):
        content = "Data;Descrição;Valor;Tipo;Conta\n31/08/2026;Mercado;42,50;débito;Conta principal\n31/08/2026;Pix recebido;100,00;crédito;Conta principal\n"
        first = parse_csv_text(content, source_name="extrato.csv")
        second = parse_csv_text(content, source_name="extrato.csv")
        self.assertEqual(len(first.records), 2)
        self.assertEqual(first.records[0]["amount"], "-42.50")
        self.assertEqual(first.records[1]["amount"], "100.00")
        self.assertEqual(
            [record["external_id"] for record in first.records],
            [record["external_id"] for record in second.records],
        )

    def test_debit_and_credit_columns_are_supported_with_row_issue(self):
        content = "date,description,debit,credit\n2026-08-31,Aluguel,900,\nruim,Sem data,,10\n"
        result = parse_csv_text(content)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0]["amount"], "-900.00")
        self.assertEqual(result.issues[0]["row"], 3)


if __name__ == "__main__":
    unittest.main()
