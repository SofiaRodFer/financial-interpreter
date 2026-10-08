from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.modules.finance.classification import (
    InvalidClassificationPath,
    TransactionClassificationService,
    TransactionNotFound,
    TransactionsNotFound,
)
from financial_interpreter.modules.finance.domain import Transaction

CATALOG = {"Despesas variáveis": {"Alimentação": ["Supermercado"]}}


def transaction(identifier: str) -> Transaction:
    return Transaction(
        id=identifier,
        source="fixture",
        account_id="account-1",
        occurred_on=date(2026, 9, 1),
        description="Mercado",
        amount=Decimal("-42.50"),
        source_category="Groceries",
        raw={"provider": "fixture"},
    )


class InMemoryClassificationRepository:
    def __init__(self, items: list[Transaction]) -> None:
        self.items = {item.id: item for item in items}
        self.writes: list[Transaction] = []

    def get(self, transaction_id: str) -> Transaction | None:
        return self.items.get(transaction_id)

    def upsert(self, item: Transaction, *, preserve_local: bool = True) -> None:
        self.writes.append(item)
        self.items[item.id] = item


def service(repository: InMemoryClassificationRepository) -> TransactionClassificationService:
    return TransactionClassificationService(repository, CATALOG)


def test_classify_marks_user_decision_and_preserves_transaction_data():
    original = transaction("one")
    repository = InMemoryClassificationRepository([original])

    updated = service(repository).classify(
        original.id,
        "Despesas variáveis",
        "Alimentação",
        "Supermercado",
    )

    assert updated.classification_origin == "manual"
    assert (
        updated.expense_category,
        updated.transaction_category,
        updated.transaction_subcategory,
    ) == ("Despesas variáveis", "Alimentação", "Supermercado")
    assert updated.amount == original.amount
    assert updated.source_category == original.source_category
    assert updated.raw == original.raw
    assert repository.writes == [updated]


def test_batch_deduplicates_ids_and_classifies_all_selected_items():
    repository = InMemoryClassificationRepository([transaction("one"), transaction("two")])

    updated = service(repository).classify_many(
        ["one", "one", "two"],
        "Despesas variáveis",
        "Alimentação",
        "Supermercado",
    )

    assert [item.id for item in updated] == ["one", "two"]
    assert [item.id for item in repository.writes] == ["one", "two"]
    assert all(item.classification_origin == "manual" for item in updated)


def test_batch_missing_item_writes_nothing():
    repository = InMemoryClassificationRepository([transaction("one")])

    with pytest.raises(TransactionsNotFound) as error:
        service(repository).classify_many(
            ["one", "missing"],
            "Despesas variáveis",
            "Alimentação",
            "Supermercado",
        )

    assert error.value.transaction_ids == ("missing",)
    assert repository.writes == []


def test_classification_rejects_paths_outside_the_catalog():
    repository = InMemoryClassificationRepository([transaction("one")])

    with pytest.raises(InvalidClassificationPath, match="fora do catálogo"):
        service(repository).classify("one", "Despesas variáveis", "Alimentação", "Inválida")

    assert repository.writes == []


def test_missing_transaction_is_reported_before_an_invalid_path():
    repository = InMemoryClassificationRepository([])

    with pytest.raises(TransactionNotFound):
        service(repository).classify("missing", "Invalid", "Invalid", "Invalid")
