from datetime import date
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.transaction_lifecycle import (
    TransactionLifecycleNotFound,
    TransactionLifecycleService,
)
from financial_interpreter.modules.finance.normalization import normalize_transaction
from financial_interpreter.infrastructure.postgres.decision_merge import preserve_local_transaction_decisions


@pytest.mark.parametrize("manual_excluded", [False, True])
def test_manual_lifecycle_survives_provider_refresh_and_reopen(tmp_path, manual_excluded):
    path = tmp_path / "finance.sqlite3"
    store = TransactionStore(path)
    incoming = normalize_transaction(
        {"external_id": "fgts", "date": "2026-10-30", "amount": "500",
         "description": "PIX recebido", "category": "Same person transfer"},
        source="pluggy_api", account_id="account-1",
    )
    store.upsert(incoming)
    classified = replace(incoming, category="FGTS", expense_category="Receitas",
                         transaction_category="Receitas", transaction_subcategory="FGTS",
                         classification_origin="manual")
    store.upsert(classified, preserve_local=False)
    service = TransactionLifecycleService(store)
    chosen = (service.exclude if manual_excluded else service.restore)(incoming.id)
    assert preserve_local_transaction_decisions(chosen, incoming).excluded is manual_excluded
    store.upsert(incoming)
    reopened = TransactionStore(path)
    reopened.exclude_system_autotransfers()
    reopened.exclude_system_card_bill_payments()
    saved = reopened.get(incoming.id)
    assert saved.excluded is manual_excluded
    assert saved.status == ("excluded" if manual_excluded else "pending")
    assert saved.category == "FGTS"
    assert saved.exportable is (not manual_excluded)


def test_manual_restore_wins_over_card_payment_detection(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    payment = replace(transaction(), amount=Decimal("15"), source_category="Credit card payment")
    counterpart = replace(transaction(), id="other", account_id="other-account")
    store.upsert(payment)
    store.upsert(counterpart)
    service = TransactionLifecycleService(store)
    service.restore(payment.id)
    service.restore(counterpart.id)
    assert store.exclude_system_card_bill_payments() == 0
    assert store.get(payment.id).exportable
    assert store.get(counterpart.id).exportable


def transaction():
    return Transaction(
        id="tx-1",
        source="pluggy_api",
        account_id="account-1",
        occurred_on=date(2026, 9, 1),
        description="Compra de teste",
        amount=Decimal("-15.00"),
        classification_origin="rule",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
        exported_at="2026-09-02T12:00:00+00:00",
        export_hash="saved-hash",
    )


def test_service_exclude_restore_preserves_classification_and_export_metadata(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(transaction())
    store.set_tags("tx-1", ["pessoal"])
    service = TransactionLifecycleService(store)

    excluded = service.exclude("tx-1")
    restored = service.restore("tx-1")

    assert excluded.excluded is True
    assert excluded.status == "excluded"
    assert restored.excluded is False
    assert restored.status == "pending"
    assert restored.classification_origin == "manual"
    assert restored.expense_category == "Despesas variáveis"
    assert restored.exported_at == "2026-09-02T12:00:00+00:00"
    assert restored.export_hash == "saved-hash"
    assert store.list_tags("tx-1") == ["pessoal"]
    with pytest.raises(TransactionLifecycleNotFound):
        service.exclude("missing")


def test_exclude_restore_routes_keep_response_and_not_found_behavior(tmp_path):
    settings = Settings(database_path=tmp_path / "finance.sqlite3")
    store = TransactionStore(settings.database_path)
    store.upsert(transaction())
    with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
        app = create_app(
            store=store,
            pluggy_connector=object(),
            secret_store=MemorySecretStore(),
        )
    endpoints = {
        route.path: route.endpoint
        for route in app.routes
        if hasattr(route, "endpoint")
    }

    request = SimpleNamespace(state=SimpleNamespace())
    excluded = endpoints["/api/transactions/{transaction_id}/exclude"](
        "tx-1", request=request
    )
    restored = endpoints["/api/transactions/{transaction_id}/restore"](
        "tx-1", request=request
    )

    assert excluded["excluded"] is True
    assert excluded["status"] == "excluded"
    assert restored["excluded"] is False
    assert restored["status"] == "pending"
    with pytest.raises(HTTPException) as caught:
        endpoints["/api/transactions/{transaction_id}/restore"](
            "missing", request=request
        )
    assert caught.value.status_code == 404
