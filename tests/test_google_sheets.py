import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from financial_interpreter.connectors.google_sheets import (
    GoogleSheetsClient,
    GoogleSheetsConfig,
)
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.modules.finance.domain import Transaction


class FakeRequest:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class TransientRequest:
    def __init__(self):
        self.calls = 0

    def execute(self):
        self.calls += 1
        if self.calls < 3:
            raise TimeoutError("timeout")
        return {"ok": True}


class FakeValues:
    def __init__(self, rows):
        self.rows = rows

    def get(self, **kwargs):
        self.last_get = kwargs
        return FakeRequest({"values": self.rows})

    def update(self, **kwargs):
        range_name = kwargs["range"]
        row_number = int(range_name.split("!")[-1].split(":")[0][1:])
        values = kwargs["body"]["values"][0]
        while len(self.rows) < row_number:
            self.rows.append([])
        self.rows[row_number - 1] = values
        return FakeRequest({})

    def append(self, **kwargs):
        self.rows.extend(kwargs["body"]["values"])
        return FakeRequest({})

    def batchUpdate(self, **kwargs):
        self.last_batch = kwargs["body"]
        for entry in kwargs["body"]["data"]:
            self.update(range=entry["range"], body={"values": entry["values"]})
        return FakeRequest({})


class FakeSpreadsheets:
    def __init__(self, rows):
        self._values = FakeValues(rows)

    def get(self, **kwargs):
        if kwargs.get("includeGridData"):
            return FakeRequest(
                {
                    "sheets": [
                        {
                            "properties": {"sheetId": 7, "title": "Listas de itens"},
                            "data": [
                                {
                                    "rowData": [
                                        {
                                            "values": [
                                                {
                                                    "userEnteredValue": {
                                                        "stringValue": "Mês"
                                                    }
                                                }
                                            ]
                                        },
                                    ]
                                }
                            ],
                        }
                    ]
                }
            )
        return FakeRequest(
            {"sheets": [{"properties": {"title": "Transacoes", "sheetId": 8}}]}
        )

    def values(self):
        return self._values

    def batchUpdate(self, **kwargs):
        return FakeRequest({})


class FakeService:
    def __init__(self, rows):
        self._spreadsheets = FakeSpreadsheets(rows)

    def spreadsheets(self):
        return self._spreadsheets


class GoogleSheetsTests(unittest.TestCase):
    def test_excluded_investment_export_preserves_exclusion_and_ignores_salary_pix(self):
        rows = []
        client = GoogleSheetsClient(MemorySecretStore(), GoogleSheetsConfig("sheet-id", Path("credentials.json")))
        client._service = FakeService(rows)
        cofrinho = replace(self.transaction(), description="Aporte na carteira Cofrinho", amount=Decimal("-100"), excluded=True, status="excluded")
        resgate = replace(cofrinho, id="resgate", description="Resgate na carteira Cofrinho", amount=Decimal("40"))
        salary_pix = replace(cofrinho, id="salary-pix", description="PIX Saque Troco")
        transactions = [cofrinho, resgate, salary_pix]
        self.assertEqual(client.preview_transactions(transactions)["inserted"], 2)
        self.assertEqual(client.sync_transactions(transactions)["inserted"], 2)
        for row, amount in zip(rows[1:], (-100, 40), strict=True):
            exported = dict(zip(rows[0], row))
            self.assertEqual(exported["categoria_fluxo_investimento"], "Renda fixa")
            self.assertEqual(exported["desconsiderada"], "sim")
            self.assertEqual(exported["valor"], amount)
        self.assertEqual(client.sync_transactions(transactions)["unchanged"], 2)

    def test_native_dates_exclusions_and_incremental_changes(self):
        rows = []
        client = GoogleSheetsClient(MemorySecretStore(), GoogleSheetsConfig("sheet-id", Path("credentials.json")))
        client._service = FakeService(rows)
        original = replace(self.transaction(), external_id="pluggy-1")
        client.sync_transactions([original])
        date_col = rows[0].index("data")
        self.assertEqual(rows[1][date_col], (date(2026, 8, 31) - date(1899, 12, 30)).days)
        self.assertEqual(client._service._spreadsheets._values.last_get["valueRenderOption"], "UNFORMATTED_VALUE")
        excluded = replace(original, excluded=True, status="consolidated", parent_id="merged")
        never_exported = replace(original, id="ignored", external_id="ignored", excluded=True)
        new = replace(original, id="new", external_id="new")
        # A restored local ID still updates the remote row by the immutable source key.
        restored = replace(excluded, id="restored")
        result = client.sync_transactions([restored, never_exported, new])
        self.assertEqual((result["updated"], result["inserted"]), (1, 1))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][rows[0].index("desconsiderada")], "sim")
        self.assertEqual(rows[1][rows[0].index("status")], "consolidated")
        self.assertEqual(client.sync_transactions([restored, never_exported, new])["unchanged"], 2)

    def transaction(self):
        return Transaction(
            id="tx-1",
            source="pluggy_api",
            account_id="account-1",
            occurred_on=date(2026, 8, 31),
            description="Mercado",
            amount=Decimal("-42.50"),
            expense_category="Despesas variáveis",
            transaction_category="Alimentação",
            transaction_subcategory="Supermercado",
            classification_origin="manual",
        )

    def test_sync_is_idempotent_and_reports_unchanged(self):
        with TemporaryDirectory() as directory:
            rows = []
            client = GoogleSheetsClient(
                MemorySecretStore(),
                GoogleSheetsConfig("sheet-id", Path(directory) / "credentials.json"),
            )
            client._service = FakeService(rows)
            self.assertEqual(
                client.sync_transactions([self.transaction()])["inserted"], 1
            )
            result = client.sync_transactions([self.transaction()])
            self.assertEqual(
                result,
                {
                    "inserted": 0,
                    "updated": 0,
                    "unchanged": 1,
                    "failed": 0,
                    "errors": [],
                    "would_initialize": False,
                    "changes": {
                        "inserted": [],
                        "updated": [],
                        "unchanged": ["tx-1"],
                    },
                },
            )

    def test_read_worksheet_grid_preserves_sheet_identity(self):
        client = GoogleSheetsClient(
            MemorySecretStore(),
            GoogleSheetsConfig("sheet-id", Path("credentials.json")),
        )
        client._service = FakeService([])
        grid = client.read_worksheet_grid("Listas de itens")
        self.assertEqual(grid.sheet_id, "7")
        self.assertEqual(grid.values[0][0], "Mês")

    def test_preview_does_not_initialize_or_write_the_sheet(self):
        with TemporaryDirectory() as directory:
            rows = []
            client = GoogleSheetsClient(
                MemorySecretStore(),
                GoogleSheetsConfig("sheet-id", Path(directory) / "credentials.json"),
            )
            client._service = FakeService(rows)
            result = client.preview_transactions([self.transaction()])
            self.assertEqual(result["inserted"], 1)
            self.assertTrue(result["would_initialize"])
            self.assertEqual(result["changes"]["inserted"], ["tx-1"])
            self.assertEqual(rows, [])

    def test_retries_transient_google_request(self):
        request = TransientRequest()
        with patch(
            "financial_interpreter.connectors.google_sheets.time.sleep"
        ) as sleep:
            self.assertEqual(GoogleSheetsClient._execute(request), {"ok": True})
        self.assertEqual(request.calls, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_populated_sheet_updates_only_changed_row(self):
        with TemporaryDirectory() as directory:
            rows = []
            client = GoogleSheetsClient(
                MemorySecretStore(),
                GoogleSheetsConfig("sheet-id", Path(directory) / "credentials.json"),
            )
            client._service = FakeService(rows)
            item = self.transaction()
            client.sync_transactions([item])
            result = client.sync_transactions(
                [replace(item, description="Mercado atualizado")]
            )
            self.assertEqual(result["inserted"], 0)
            self.assertEqual(result["updated"], 1)
            self.assertEqual(result["changes"]["updated"], ["tx-1"])


if __name__ == "__main__":
    unittest.main()
