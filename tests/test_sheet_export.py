from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from financial_interpreter.connectors.google_sheets import (
    GoogleSheetsClient,
    GoogleSheetsConfig,
)
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.sheet_export import (
    TransactionSheetExportService,
)
from tests.test_google_sheets import FakeService


def classified_transaction(transaction_id: str, *, raw=None, parent_id=None):
    return Transaction(
        id=transaction_id,
        source="manual" if parent_id is None else "derived",
        account_id="card",
        occurred_on=date(2026, 8, 1),
        description=f"Transação {transaction_id}",
        amount=Decimal("-40.00"),
        classification_origin="manual",
        expense_category="Despesas adicionais",
        transaction_category="Outros",
        transaction_subcategory="Compras gerais",
        parent_id=parent_id,
        raw=raw or {},
    )


def test_export_service_preserves_preview_selection_alias_and_sync_state(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    parent = classified_transaction("parent", raw={"children": ["child"]})
    child = classified_transaction("child", parent_id="parent")
    store.upsert(parent)
    store.upsert(child)
    store.save_account(
        {
            "account_id": "card",
            "source": "manual",
            "api_name": "Original",
            "alias": "Meu cartão",
        }
    )
    rows = []
    sheets = GoogleSheetsClient(
        MemorySecretStore(),
        GoogleSheetsConfig("test", Path("unused.json")),
    )
    sheets._service = FakeService(rows)
    export = TransactionSheetExportService(store, sheets)

    preview = export.preview(["child"])

    assert preview["inserted"] == 2
    assert {"parent", "child"} == set(preview["changes"]["inserted"])
    assert rows == []
    assert store.get(parent.id).exported_at is None
    assert store.get(child.id).export_hash is None

    synced = export.export(["child"])

    assert synced["inserted"] == 2
    assert rows[1][rows[0].index("conta_nome")] == "Meu cartão"
    assert store.get(parent.id).export_hash
    assert store.get(child.id).exported_at
    assert export.preview(["child"])["unchanged"] == 2

    store.upsert(
        replace(store.get(child.id), excluded=True, status="excluded"),
        preserve_local=False,
    )
    changed = export.export(["child"])

    assert changed["updated"] == 1
    assert changed["changes"]["updated"] == ["child"]
    assert changed["unchanged"] == 1
