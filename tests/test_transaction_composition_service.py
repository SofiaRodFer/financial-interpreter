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
from financial_interpreter.modules.finance.domain import SplitPart, Transaction
from financial_interpreter.modules.finance.transaction_composition import (
    TransactionCompositionNotFound,
    TransactionCompositionService,
    TransactionCompositionValidationError,
)


def add_transactions(store):
    items = [
        Transaction(
            id="first",
            source="pluggy_api",
            account_id="account-1",
            occurred_on=date(2026, 8, 1),
            description="Compra um",
            amount=Decimal("-30.00"),
        ),
        Transaction(
            id="second",
            source="pluggy_api",
            account_id="account-1",
            occurred_on=date(2026, 8, 2),
            description="Compra dois",
            amount=Decimal("-20.00"),
        ),
    ]
    store.upsert_many(items)
    return items


def test_composition_service_joins_and_splits_through_sqlite(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    originals = add_transactions(store)
    service = TransactionCompositionService(store)

    consolidated, joined_children = service.join(
        [item.id for item in originals],
        description="Compra consolidada",
    )
    updated, split_children = service.split(
        consolidated.id,
        [
            SplitPart("Compra um", Decimal("-30.00")),
            SplitPart("Compra dois", Decimal("-20.00")),
        ],
    )

    assert consolidated.amount == Decimal("-50.00")
    assert len(joined_children) == 2
    assert all(store.get(item.id).parent_id == consolidated.id for item in joined_children)
    assert updated.status == "split"
    assert updated.excluded is True
    assert len(split_children) == 2
    assert all(store.get(item.id).parent_id == consolidated.id for item in split_children)
    assert store.get("first").status == "consolidated"
    assert store.get("second").excluded is True


def test_composition_service_rejects_missing_and_invalid_operations_without_partial_write(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    originals = add_transactions(store)
    before = store.list(include_replaced=True)
    service = TransactionCompositionService(store)

    with pytest.raises(TransactionCompositionNotFound):
        service.join(["first", "missing"], description="Incompleta")
    with pytest.raises(TransactionCompositionValidationError, match="pelo menos duas"):
        service.join(["first"], description="Uma só")
    with pytest.raises(TransactionCompositionValidationError, match="soma das partes"):
        service.split(
            originals[0].id,
            [SplitPart("Uma", Decimal("-10")), SplitPart("Duas", Decimal("-10"))],
        )

    assert store.list(include_replaced=True) == before


def test_composition_rejects_stale_originals_without_changing_any_rows(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    originals = add_transactions(store)
    store.upsert(replace(originals[1], amount=Decimal("-25.00")))
    before = store.list(include_replaced=True)
    with pytest.raises(ValueError, match="foi alterada"):
        store.save_composition(
            [replace(originals[0], status="consolidated", excluded=True)], originals=originals,
        )
    assert store.list(include_replaced=True) == before


def test_join_split_routes_keep_response_and_http_error_contracts(tmp_path):
    settings = Settings(database_path=tmp_path / "finance.sqlite3")
    store = TransactionStore(settings.database_path)
    add_transactions(store)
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

    joined = endpoints["/api/transactions/join"](
        SimpleNamespace(
            transaction_ids=["first", "second"],
            description="Compra consolidada",
            category=None,
            reporting_amount=None,
            reporting_currency=None,
        ),
        http_request=request,
    )
    split = endpoints["/api/transactions/{transaction_id}/split"](
        joined["transaction"]["id"],
        SimpleNamespace(
            parts=[
                {"description": "Uma", "amount": "-30", "category": None},
                {"description": "Duas", "amount": "-20", "category": None},
            ]
        ),
        http_request=request,
    )

    assert joined["transaction"]["amount"] == "-50.00"
    assert split["items"][0]["status"] == "split"
    assert len(split["items"]) == 3
    with pytest.raises(HTTPException) as missing:
        endpoints["/api/transactions/join"](
            SimpleNamespace(
                transaction_ids=["missing", "other"],
                description="Falha",
                category=None,
                reporting_amount=None,
                reporting_currency=None,
            ),
            http_request=request,
        )
    assert missing.value.status_code == 404
