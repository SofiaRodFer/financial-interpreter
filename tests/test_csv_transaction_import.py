from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification_rules import ExclusionRule
from financial_interpreter.modules.finance.csv_import import (
    CSVImportDocumentError,
    CSVImportFile,
    TransactionCSVImportService,
)
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)


def service(store: TransactionStore) -> TransactionCSVImportService:
    return TransactionCSVImportService(store, TransactionRuleApplicationService(store))


def test_csv_import_applies_rules_persists_accounts_and_is_idempotent(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.save_exclusion_rule(
        ExclusionRule.create(
            name="Tarifas",
            match_type="contains",
            pattern="tarifa",
        )
    )
    content = (
        b"date,description,amount,account_id\n"
        b"2026-09-01,Tarifa de conta,12.50,checking\n"
    )
    imported = [CSVImportFile("setembro.csv", content)]

    first = service(store).import_files(imported)
    transaction = store.list()[0]
    second = service(store).import_files(imported)

    assert first.count == second.count == 1
    assert first.files == ["setembro.csv"]
    assert first.issues == []
    assert transaction.source == "csv"
    assert transaction.classification_origin == "exclusion_rule"
    assert transaction.excluded
    assert store.list_accounts()[0]["account_id"] == "checking"
    assert len(store.list()) == 1
    assert store.list()[0].source_key == transaction.source_key


def test_csv_import_reports_row_issues_and_does_not_persist_partial_files(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    with pytest.raises(CSVImportDocumentError, match="está vazio") as caught:
        service(store).import_files(
            [
                CSVImportFile(
                    "valid.csv",
                    b"date,description,amount\n2026-09-01,Mercado,-20.00\n",
                ),
                CSVImportFile("broken.csv", b""),
            ]
        )
    assert caught.value.filename == "broken.csv"
    assert store.list() == []
    assert store.list_accounts() == []

    summary = service(store).import_files(
        [
            CSVImportFile(
                "issues.csv",
                b"date,description,amount\n2026-09-01,Mercado,-20.00\nbad,Sem data,10\n",
            )
        ]
    )
    assert summary.count == 1
    assert summary.issues[0]["file"] == "issues.csv"
    assert summary.issues[0]["row"] == 3


def test_csv_import_route_keeps_existing_upload_response_shape(tmp_path):
    database_path = tmp_path / "finance.sqlite3"
    store = TransactionStore(database_path)
    with patch(
        "financial_interpreter.api.app.Settings.from_env",
        return_value=Settings(database_path=database_path),
    ):
        app = create_app(
            store=store,
            secret_store=MemorySecretStore(),
            pluggy_connector=object(),
        )

    content = b"date,description,amount\n2026-09-01,Mercado,-20.00\n"
    with TestClient(app) as client:
        first = client.post(
            "/api/import/csv/files",
            files=[("files", ("setembro.csv", content, "text/csv"))],
        )
        repeated = client.post(
            "/api/import/csv/files",
            files=[("files", ("setembro.csv", content, "text/csv"))],
        )

    assert first.status_code == repeated.status_code == 200
    assert first.json()["status"] == "imported"
    assert first.json()["count"] == repeated.json()["count"] == 1
    assert first.json()["files"] == ["setembro.csv"]
    assert first.json()["issues"] == []
    assert len(store.list()) == 1
