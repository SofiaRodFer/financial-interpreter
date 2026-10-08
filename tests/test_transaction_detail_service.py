from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.category_catalog import load_category_catalog
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.transaction_detail import (
    TransactionDetailNotFound,
    TransactionDetailService,
)
from financial_interpreter.modules.finance.transaction_tags import TransactionTagService


def test_detail_service_loads_account_tags_and_join_children_from_sqlite(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    parent = Transaction(
        id="joined",
        source="derived",
        account_id="multiple",
        occurred_on=date(2026, 8, 30),
        description="Compra consolidada",
        amount=Decimal("-80"),
        kind="consolidated",
        raw={"children": ["first", "second"]},
    )
    children = [
        Transaction(
            id=transaction_id,
            source="pluggy_api",
            account_id=account_id,
            occurred_on=date(2026, 8, 30),
            description=description,
            amount=Decimal(amount),
            parent_id=parent.id,
            status="consolidated",
            excluded=True,
        )
        for transaction_id, account_id, description, amount in (
            ("first", "card", "Compra um", "-100"),
            ("second", "cash", "Reembolso", "20"),
        )
    ]
    store.upsert_many([parent, *children])
    store.save_account(
        {
            "account_id": "multiple",
            "source": "derived",
            "api_name": "Múltiplas contas",
            "alias": "Compras conciliadas",
        }
    )
    store.set_tags(parent.id, ["conferida"])
    service = TransactionDetailService(
        store,
        load_category_catalog(),
        TransactionTagService(store),
    )

    detail = service.get(parent.id)

    assert detail.transaction.id == "joined"
    assert detail.account["alias"] == "Compras conciliadas"
    assert detail.tags == ["conferida"]
    assert detail.parent is None
    assert {item.id for item in detail.children} == {"first", "second"}


def test_detail_service_raises_for_unknown_transaction(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    service = TransactionDetailService(
        store,
        load_category_catalog(),
        TransactionTagService(store),
    )

    with pytest.raises(TransactionDetailNotFound):
        service.get("missing")
