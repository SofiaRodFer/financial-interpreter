import asyncio
import unittest
import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from starlette.datastructures import UploadFile

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction


def workbook_bytes() -> bytes:
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheets><sheet name="Listas de itens" sheetId="1" r:id="rId1"/></sheets>
            </workbook>""",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Target="worksheets/sheet1.xml"
                Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"/>
            </Relationships>""",
        )
        archive.writestr(
            "xl/sharedStrings.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">
              <si><t>Janeiro</t></si><si><t>Variáveis</t></si>
              <si><t>Habitação</t></si><si><t>Cachorro</t></si>
            </sst>""",
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="E1" t="s"><v>0</v></c></row>
                <row r="2">
                  <c r="B2" t="s"><v>1</v></c><c r="C2" t="s"><v>2</v></c>
                  <c r="D2" t="s"><v>3</v></c><c r="E2"><f>70+50</f><v>120</v></c>
                </row>
              </sheetData>
            </worksheet>""",
        )
    return output.getvalue()


class ReconciliationWebTests(unittest.TestCase):
    def test_uploads_xlsx_and_reconciles_against_pluggy_transactions(self):
        with TemporaryDirectory() as directory:
            settings = Settings(database_path=Path(directory) / "db.sqlite3")
            store = TransactionStore(settings.database_path)
            for transaction_id, amount in (("first", "-70"), ("second", "-50")):
                store.upsert(
                    Transaction(
                        id=transaction_id,
                        source="pluggy_api",
                        account_id="account-1",
                        occurred_on=date(2026, 1, 10),
                        description=transaction_id,
                        amount=Decimal(amount),
                    )
                )
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = create_app(
                    store=store,
                    pluggy_connector=object(),
                    secret_store=MemorySecretStore(),
                )
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/reconciliation/spreadsheet"
            )
            payload = asyncio.run(
                endpoint(
                    http_request=object(),
                    file=UploadFile(
                        filename="controle.xlsx", file=BytesIO(workbook_bytes())
                    ),
                    worksheet="Listas de itens",
                    year=2026,
                )
            )

            self.assertEqual(payload["summary"]["matched"], 1)
            self.assertEqual(payload["summary"]["matched_transactions"], 2)
            self.assertEqual(payload["source"], "pluggy_api")


if __name__ == "__main__":
    unittest.main()
