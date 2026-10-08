from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification import (
    InvalidClassificationPath,
    TransactionClassificationStageService,
    TransactionNotFound,
)
from financial_interpreter.modules.finance.domain import Transaction

CATALOG = {
    "Despesas fixas": {
        "Habitação": ["Condomínio"],
        "Transporte": ["Ônibus"],
    },
    "Despesas variáveis": {"Habitação": ["Hotel"]},
}


def original_transaction() -> Transaction:
    return Transaction(
        id="tx-stage",
        source="fixture",
        account_id="account-1",
        occurred_on=date(2026, 9, 1),
        description="Pagamento",
        amount=Decimal("-24.80"),
        category="Categoria antiga",
        expense_category="Despesa antiga",
        transaction_category="Grupo antigo",
        transaction_subcategory="Subcategoria antiga",
        classification_origin="rule",
        raw={"fixture": "preservar"},
    )


def test_category_steps_preserve_data_and_clear_dependent_choices(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    original = original_transaction()
    store.upsert(original)
    service = TransactionClassificationStageService(store, CATALOG)

    transaction_category = service.set_transaction_category("tx-stage", "Habitação")
    assert transaction_category.expense_category is None
    assert transaction_category.transaction_subcategory is None
    assert transaction_category.category is None

    expense_category = service.set_expense_category("tx-stage", "Despesas fixas")
    assert expense_category.transaction_category == "Habitação"
    assert expense_category.transaction_subcategory is None
    assert expense_category.category is None

    subcategory = service.set_subcategory("tx-stage", "Condomínio")
    assert subcategory.category == "Condomínio"
    assert subcategory.transaction_subcategory == "Condomínio"
    assert subcategory.exportable

    changed_parent = service.set_transaction_category("tx-stage", "Transporte")
    persisted = store.get("tx-stage")
    assert changed_parent.expense_category == "Despesas fixas"
    assert changed_parent.transaction_subcategory is None
    assert changed_parent.category is None
    assert persisted == changed_parent
    assert persisted.amount == original.amount
    assert persisted.raw == original.raw
    assert persisted.classification_origin == "manual"


def test_invalid_stage_choices_do_not_write_to_sqlite(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(original_transaction())
    service = TransactionClassificationStageService(store, CATALOG)

    with pytest.raises(InvalidClassificationPath, match="fora do catálogo"):
        service.set_transaction_category("tx-stage", "Inexistente")
    service.set_transaction_category("tx-stage", "Habitação")
    current = store.get("tx-stage")

    with pytest.raises(InvalidClassificationPath, match="incompatível"):
        service.set_expense_category("tx-stage", "Inexistente")
    with pytest.raises(InvalidClassificationPath, match="incompatível"):
        service.set_subcategory("tx-stage", "Ônibus")

    assert store.get("tx-stage") == current


def test_missing_transaction_is_reported_for_each_classification_stage(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    service = TransactionClassificationStageService(store, CATALOG)

    with pytest.raises(TransactionNotFound):
        service.set_transaction_category("missing", "Habitação")
    with pytest.raises(TransactionNotFound):
        service.set_expense_category("missing", "Despesas fixas")
    with pytest.raises(TransactionNotFound):
        service.set_subcategory("missing", "Condomínio")
    with pytest.raises(TransactionNotFound):
        service.set_legacy_category("missing", "Categoria")


def test_legacy_category_replaces_the_path_and_can_be_cleared(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    original = original_transaction()
    store.upsert(original)
    service = TransactionClassificationStageService(store, CATALOG)

    updated = service.set_legacy_category("tx-stage", "Categoria simples")
    assert updated.category == "Categoria simples"
    assert updated.expense_category is None
    assert updated.transaction_category is None
    assert updated.transaction_subcategory is None
    assert updated.classification_origin == "manual"
    assert updated.amount == original.amount
    assert updated.raw == original.raw

    cleared = service.set_legacy_category("tx-stage", None)
    assert cleared.category is None
    assert cleared.classification_origin is None
    assert store.get("tx-stage") == cleared
