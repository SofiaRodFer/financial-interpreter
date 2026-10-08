from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.transaction_tags import (
    TransactionTagService,
    TransactionTagsNotFound,
    TransactionTagsValidationError,
)


def test_tag_service_normalizes_and_lists_tags_through_sqlite(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(
        Transaction(
            id="tx-1",
            source="manual",
            account_id="manual",
            occurred_on=date(2026, 9, 1),
            description="Compra",
            amount=Decimal("-20"),
        )
    )
    service = TransactionTagService(store)

    tags = service.replace("tx-1", [" Casa ", "recorrente", "casa", ""])

    assert tags == ["Casa", "recorrente"]
    assert service.list("tx-1") == ["Casa", "recorrente"]


def test_tag_service_preserves_missing_and_validation_errors_without_data_loss(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(
        Transaction(
            id="tx-1",
            source="manual",
            account_id="manual",
            occurred_on=date(2026, 9, 1),
            description="Compra",
            amount=Decimal("-20"),
        )
    )
    service = TransactionTagService(store)
    service.replace("tx-1", ["preservada"])

    with pytest.raises(TransactionTagsValidationError, match="no máximo 20"):
        service.replace("tx-1", [f"tag-{index}" for index in range(21)])
    with pytest.raises(TransactionTagsNotFound):
        service.replace("missing", ["tag"])

    assert service.list("tx-1") == ["preservada"]
