from datetime import date
from decimal import Decimal

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.legacy_classification_repair import (
    LegacyManualClassificationRepairService,
)


def manual_transaction(transaction_id, *, category, **values):
    description = values.pop("description", "Lançamento manual sintético")
    return Transaction(
        id=transaction_id,
        source="manual",
        account_id="manual-account",
        occurred_on=date(2026, 10, 1),
        description=description,
        amount=Decimal("-32.10"),
        category=category,
        **values,
    )


def test_legacy_manual_classification_is_repaired_once_and_keeps_lifecycle(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(
        manual_transaction(
            "legacy-manual",
            category="Conta de energia",
            status="excluded",
            excluded=True,
        )
    )
    store.upsert(
        manual_transaction(
            "already-complete",
            category="Moradia",
            description="Lançamento já classificado",
            expense_category="Despesas fixas",
            transaction_category="Moradia",
            transaction_subcategory="Aluguel",
            classification_origin="manual",
        )
    )

    service = LegacyManualClassificationRepairService(
        store,
        lambda value: (
            ("Despesas fixas", "Moradia", "Contas")
            if value == "Conta de energia"
            else None
        ),
    )

    assert service.repair() == 1
    repaired = store.get("legacy-manual")
    assert repaired.category == "Contas"
    assert repaired.expense_category == "Despesas fixas"
    assert repaired.transaction_category == "Moradia"
    assert repaired.transaction_subcategory == "Contas"
    assert repaired.classification_origin == "manual"
    assert repaired.status == "excluded"
    assert repaired.excluded is True
    assert service.repair() == 0
    assert store.get("already-complete").transaction_subcategory == "Aluguel"


def test_repair_skips_non_manual_and_unrecognized_legacy_categories(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(
        Transaction(
            id="pluggy-entry",
            source="pluggy_api",
            account_id="account-1",
            occurred_on=date(2026, 10, 1),
            description="Compra Pluggy",
            amount=Decimal("-12.00"),
            category="Conta de energia",
        )
    )
    store.upsert(
        manual_transaction("unknown-manual", category="Rótulo desconhecido")
    )
    service = LegacyManualClassificationRepairService(
        store,
        lambda value: (
            ("Despesas fixas", "Moradia", "Contas")
            if value == "Conta de energia"
            else None
        ),
    )

    assert service.repair() == 0
    assert store.get("pluggy-entry").expense_category is None
    assert store.get("unknown-manual").expense_category is None
