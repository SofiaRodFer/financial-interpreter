from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from financial_interpreter.connectors.sheet_history import WorksheetGrid, parse_grid
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.sheet_reconciliation import (
    HistoricalSheetReconciliationService,
    HistoryWorkbookError,
)


class SyntheticWorkbookParser:
    def __init__(self):
        self.calls = []

    def __call__(self, path, *, sheet_name, year, source_document_id=None):
        self.calls.append((Path(path).read_bytes(), sheet_name, year, source_document_id))
        values = [
            ["Mês", None, None, None, "Janeiro"],
            [None, "Variáveis", "Habitação", "Cachorro", 120],
        ]
        formulas = [[None] * 5 for _ in values]
        formulas[1][4] = "=70+50"
        return parse_grid(
            WorksheetGrid("Listas de itens", values, formulas, "sheet-1"),
            source_document_id=source_document_id or "",
            year=year,
        )


def test_reconciliation_service_matches_without_mutating_transactions(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    for transaction_id, amount in (("first", "-70"), ("second", "-50")):
        store.upsert(
            Transaction(
                id=transaction_id,
                source="pluggy_api",
                account_id="account-1",
                occurred_on=date(2026, 1, 10),
                description=transaction_id,
                amount=Decimal(amount),
                expense_category="Despesas variáveis",
                transaction_category="Habitação",
                transaction_subcategory="Cachorro",
                classification_origin="manual",
            )
        )
    before = store.list()
    parser = SyntheticWorkbookParser()
    service = HistoricalSheetReconciliationService(store, parser)

    result = service.reconcile_upload(
        content=b"synthetic workbook bytes",
        filename="controle.xlsx",
        worksheet="Listas de itens",
        year=2026,
    )

    assert result["summary"]["matched"] == 1
    assert result["summary"]["matched_transactions"] == 2
    assert result["items"][0]["status"] == "matched"
    assert store.list() == before
    assert parser.calls[0][:3] == (
        b"synthetic workbook bytes",
        "Listas de itens",
        2026,
    )
    assert parser.calls[0][3].startswith("reconciliation-upload:")


def test_reconciliation_service_attaches_upload_name_to_parse_error(tmp_path):
    class InvalidWorkbookParser:
        def __call__(self, *_args, **_kwargs):
            raise ValueError("aba ausente")

    service = HistoricalSheetReconciliationService(
        TransactionStore(tmp_path / "finance.sqlite3"),
        InvalidWorkbookParser(),
    )

    with pytest.raises(HistoryWorkbookError, match="aba ausente") as caught:
        service.reconcile_upload(
            content=b"synthetic invalid workbook",
            filename="invalida.xlsx",
            worksheet="Listas de itens",
            year=2026,
        )

    assert caught.value.filename == "invalida.xlsx"
