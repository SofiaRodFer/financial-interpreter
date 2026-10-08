from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.connectors.sheet_history import (
    HistoricalEntry,
    HistoryParseResult,
    ParseIssue,
)
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.historical_entries import (
    HistoricalEntriesService,
)
from financial_interpreter.modules.finance.sheet_history_import import (
    GoogleSheetHistoryImportService,
)


def parsed_history(*, amount: str = "243.00") -> HistoryParseResult:
    entry = HistoricalEntry(
        source_document_id="test-spreadsheet",
        source_sheet_id="sheet-1",
        source_sheet_name="Listas de itens",
        source_cell="E2",
        period="2026-01",
        date_precision="month",
        expense_category="Despesas variáveis",
        transaction_category="Habitação",
        transaction_subcategory="Cachorro",
        component_index=0,
        amount=Decimal(amount),
        formula="=243",
        effective_cell_value=Decimal(amount),
    )
    issue = ParseIssue(
        source_cell="F2",
        formula="=SUM(A1:A2)",
        message="Referência de célula requer revisão",
        effective_cell_value=Decimal("50"),
    )
    return HistoryParseResult((entry,), (issue,))


class SyntheticHistoryReader:
    def __init__(self):
        self.calls = []

    def read_history(self, *, worksheet: str, year: int):
        self.calls.append((worksheet, year))
        return parsed_history()


def test_import_service_persists_and_reimports_entries_idempotently(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    reader = SyntheticHistoryReader()
    service = GoogleSheetHistoryImportService(store, reader)

    first = service.import_history(worksheet="Listas de itens", year=2026)
    second = service.import_history(worksheet="Listas de itens", year=2026)

    assert reader.calls == [("Listas de itens", 2026)] * 2
    assert first.parsed.as_dict()["summary"] == {"entries": 1, "issues": 1}
    assert first.persistence == {"inserted": 1, "updated": 0, "removed": 0}
    assert second.persistence == {"inserted": 0, "updated": 1, "removed": 0}
    assert store.list_historical_entries("test-spreadsheet")[0]["amount"] == "243.00"
    assert HistoricalEntriesService(store).list("test-spreadsheet")[0]["amount"] == (
        "243.00"
    )


def test_history_import_route_keeps_config_defaults_and_response_shape(tmp_path):
    settings = Settings(
        database_path=tmp_path / "finance.sqlite3",
        historical_worksheet="Planilha de teste",
        historical_year=2025,
    )
    store = TransactionStore(settings.database_path)
    reader = SyntheticHistoryReader()
    with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
        app = create_app(
            store=store,
            sheets_client=reader,
            pluggy_connector=object(),
            secret_store=MemorySecretStore(),
        )
    endpoint = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == "/api/import/google-sheet-history"
    )

    result = endpoint(
        SimpleNamespace(worksheet=None, year=None),
        http_request=SimpleNamespace(state=SimpleNamespace()),
    )

    assert reader.calls == [("Planilha de teste", 2025)]
    assert result["status"] == "imported"
    assert result["worksheet"] == "Planilha de teste"
    assert result["year"] == 2025
    assert result["summary"] == {
        "entries": 1,
        "issues": 1,
        "inserted": 1,
        "updated": 0,
        "removed": 0,
    }
    assert result["issues"][0]["source_cell"] == "F2"
    entries_endpoint = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == "/api/historical-entries"
    )
    entries = entries_endpoint(
        request=SimpleNamespace(state=SimpleNamespace()),
        source_document_id="test-spreadsheet",
    )
    assert entries["items"] == store.list_historical_entries("test-spreadsheet")
