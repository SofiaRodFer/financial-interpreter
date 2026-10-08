from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.manual_transaction import (
    ManualTransactionService,
    ManualTransactionValidationError,
)
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)


def test_manual_transaction_service_normalizes_classifies_and_saves_account(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    path = ("Despesas variáveis", "Alimentação", "Supermercado")
    service = ManualTransactionService(
        store,
        TransactionRuleApplicationService(store),
        lambda value: path if value == '["Despesas variáveis", "Alimentação", "Supermercado"]' else None,
    )

    transaction = service.create(
        occurred_on=date(2026, 8, 31),
        description=" Compra no mercado ",
        amount="42,50",
        direction=" DEBIT ",
        account_id=" conta-1 ",
        category='["Despesas variáveis", "Alimentação", "Supermercado"]',
    )

    assert transaction.amount == Decimal("-42.50")
    assert transaction.description == "Compra no mercado"
    assert transaction.classification_origin == "manual"
    assert transaction.category == "Supermercado"
    assert store.get(transaction.id) == transaction
    assert store.list_accounts()[0]["account_id"] == "conta-1"


@pytest.mark.parametrize(
    ("description", "direction", "amount", "category", "message"),
    [
        (" ", "debit", "10", None, "Informe uma descrição"),
        ("Compra", "cash", "10", None, "Tipo de lançamento inválido"),
        ("Compra", "debit", "bad", None, "Valor inválido:"),
        ("Compra", "debit", "10", "Categoria que não existe", "Categoria manual inválida"),
    ],
)
def test_invalid_manual_transaction_does_not_persist(
    tmp_path,
    description,
    direction,
    amount,
    category,
    message,
):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    service = ManualTransactionService(
        store,
        TransactionRuleApplicationService(store),
        lambda _value: None,
    )

    with pytest.raises(ManualTransactionValidationError, match=message):
        service.create(
            occurred_on=date(2026, 8, 31),
            description=description,
            amount=amount,
            direction=direction,
            account_id="manual",
            category=category,
        )

    assert store.list() == []
    assert store.list_accounts() == []
