from datetime import date
from decimal import Decimal

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.transaction_health import (
    TransactionHealthService,
)


def transaction(identifier: str, **values) -> Transaction:
    return Transaction(
        id=identifier,
        source="fixture",
        account_id="account",
        occurred_on=date(2026, 9, 5),
        description=identifier,
        amount=Decimal("-10"),
        **values,
    )


def test_health_metrics_count_pending_and_exportable_from_sqlite(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert_many(
        [
            transaction("pending"),
            transaction(
                "exportable",
                status="posted",
                classification_origin="manual",
                expense_category="Despesas variáveis",
                transaction_category="Alimentação",
                transaction_subcategory="Supermercado",
                category="Alimentação",
            ),
            transaction("excluded", excluded=True),
            transaction("joined", status="consolidated"),
        ]
    )
    service = TransactionHealthService(store)

    metrics = service.summarize()

    assert metrics.transaction_count == 4
    assert metrics.pending_count == 2
    assert metrics.exportable_count == 1


def test_health_metrics_for_empty_repository_are_zero(tmp_path):
    service = TransactionHealthService(TransactionStore(tmp_path / "finance.sqlite3"))

    metrics = service.summarize()

    assert metrics.transaction_count == 0
    assert metrics.pending_count == 0
    assert metrics.exportable_count == 0
