from dataclasses import replace
from datetime import date
from decimal import Decimal

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification_rules import (
    ClassificationRule,
    ExclusionRule,
    RuleCondition,
)
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)
from financial_interpreter.modules.finance.rule_reapplication import (
    TransactionRuleReapplicationService,
)


def transaction(identifier: str, description: str, **values) -> Transaction:
    return Transaction(
        id=identifier,
        source="fixture",
        account_id="account-1",
        occurred_on=date(2026, 9, 1),
        description=description,
        amount=Decimal("-24.80"),
        **values,
    )


def classification_rule() -> ClassificationRule:
    return ClassificationRule.create(
        name="Mercado",
        match_type="contains",
        pattern="Zaffari",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
    )


def exclusion_rule() -> ExclusionRule:
    return ExclusionRule.create(
        name="Compra interna",
        match_type="contains",
        pattern="Coffee",
    )


def test_exclusion_precedes_classification_and_manual_decisions_are_preserved(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.save_rule(classification_rule())
    store.save_exclusion_rule(exclusion_rule())
    service = TransactionRuleApplicationService(store)
    excluded = transaction("excluded", "Coffee Zaffari")
    manual = transaction(
        "manual",
        "Coffee Zaffari",
        category="Classificação pessoal",
        classification_origin="manual",
    )

    result = service.apply([excluded, manual])

    assert result[0].classification_origin == "exclusion_rule"
    assert result[0].excluded
    assert result[0].status == "excluded"
    assert result[0].category is None
    assert result[1] == manual


def test_removed_rules_clear_only_their_previous_automatic_decisions(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    classify = classification_rule()
    store.save_rule(classify)
    service = TransactionRuleApplicationService(store)
    item = transaction("classified", "Compra Zaffari")

    classified = service.apply([item])[0]
    assert classified.classification_origin == "rule"
    assert classified.transaction_subcategory == "Supermercado"

    assert store.delete_rule(classify.id)
    cleared = service.apply([classified])[0]
    assert cleared.classification_origin is None
    assert cleared.category is None
    assert not cleared.exportable

    store.save_rule(classify)
    exclude = exclusion_rule()
    store.save_exclusion_rule(exclude)
    hidden = service.apply([transaction("hidden", "Coffee Zaffari")])[0]
    assert hidden.classification_origin == "exclusion_rule"
    assert hidden.status == "excluded"

    assert store.delete_exclusion_rule(exclude.id)
    restored = service.apply([hidden])[0]
    assert restored.classification_origin == "rule"
    assert restored.status == "pending"
    assert not restored.excluded
    assert restored.transaction_subcategory == "Supermercado"


def test_rule_reapplication_updates_automatic_rows_and_keeps_manual_and_system(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    rule = classification_rule()
    store.save_rule(rule)
    classified = transaction("classified", "Compra Zaffari")
    manual = transaction(
        "manual",
        "Compra Zaffari pessoal",
        category="Categoria manual",
        classification_origin="manual",
    )
    system = transaction(
        "system",
        "Compra Zaffari transferência",
        category="Autotransferências",
        classification_origin="system",
    )
    for item in (classified, manual, system):
        store.upsert(item)

    application = TransactionRuleApplicationService(store)
    reapplication = TransactionRuleReapplicationService(store, application)
    assert reapplication.reapply_all() == 1
    assert store.get("classified").classification_origin == "rule"
    assert store.get("manual") == manual
    assert store.get("system") == system

    changed_rule = replace(
        rule,
        pattern="Angeloni",
        conditions=(RuleCondition("contains", "Angeloni"),),
    )
    store.save_rule(changed_rule)
    assert reapplication.reapply_all() == 1
    assert store.get("classified").classification_origin is None
    assert store.get("classified").category is None
    assert store.get("manual") == manual
    assert store.get("system") == system
    assert reapplication.reapply_all() == 0
