from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification import (
    InvalidClassificationPath,
)
from financial_interpreter.modules.finance.classification_rules import RuleCondition
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)
from financial_interpreter.modules.finance.rule_management import (
    ClassificationRuleManagementService,
    ClassificationRuleNotFound,
    InvalidClassificationRule,
)
from financial_interpreter.modules.finance.rule_reapplication import (
    TransactionRuleReapplicationService,
)

CATALOG = {"Despesas variáveis": {"Alimentação": ["Supermercado"]}}


def condition(value: str = "Zaffari") -> tuple[RuleCondition, ...]:
    return (RuleCondition("contains", value),)


def service(store: TransactionStore) -> ClassificationRuleManagementService:
    application = TransactionRuleApplicationService(store)
    reapplication = TransactionRuleReapplicationService(store, application)
    return ClassificationRuleManagementService(store, CATALOG, reapplication)


def test_create_duplicate_update_and_delete_use_the_sqlite_repository(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(
        Transaction(
            id="tx-rule",
            source="fixture",
            account_id="account-1",
            occurred_on=date(2026, 9, 1),
            description="Compra Zaffari",
            amount=Decimal("-35.00"),
        )
    )
    rules = service(store)

    created = rules.create(
        name="  Mercado  ",
        conditions=condition(),
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
    )
    assert created.created is True
    assert created.rule.name == "Mercado"
    assert created.affected == 1
    assert store.get("tx-rule").classification_origin == "rule"
    assert rules.list() == [created.rule]

    duplicate = rules.create(
        name="Outro nome",
        conditions=condition(),
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
    )
    assert duplicate.created is False
    assert duplicate.rule.id == created.rule.id
    assert duplicate.affected == 0
    assert len(store.list_rules()) == 1

    updated = rules.update(
        rules.get(created.rule.id),
        name="Mercado atualizado",
        conditions=condition("Angeloni"),
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
    )
    assert updated.rule.id == created.rule.id
    assert updated.rule.enabled
    assert updated.affected == 1
    assert store.get("tx-rule").classification_origin is None
    assert store.get("tx-rule").category is None

    assert rules.delete(created.rule.id) == 0
    assert rules.list() == []
    assert store.list_rules() == []
    with pytest.raises(ClassificationRuleNotFound):
        rules.delete(created.rule.id)


def test_invalid_rule_data_is_rejected_before_saving(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    rules = service(store)

    with pytest.raises(InvalidClassificationRule, match="nome da regra"):
        rules.create(
            name=" ",
            conditions=condition(),
            expense_category="Despesas variáveis",
            transaction_category="Alimentação",
            transaction_subcategory="Supermercado",
        )
    with pytest.raises(InvalidClassificationRule, match="condição"):
        rules.create(
            name="Sem condições",
            conditions=(),
            expense_category="Despesas variáveis",
            transaction_category="Alimentação",
            transaction_subcategory="Supermercado",
        )
    with pytest.raises(InvalidClassificationPath, match="fora do catálogo"):
        rules.create(
            name="Caminho inválido",
            conditions=condition(),
            expense_category="Despesas variáveis",
            transaction_category="Alimentação",
            transaction_subcategory="Categoria inexistente",
        )

    assert store.list_rules() == []
