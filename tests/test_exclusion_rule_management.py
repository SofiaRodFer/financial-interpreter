from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification_rules import RuleCondition
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.exclusion_rule_management import (
    ExclusionRuleManagementService,
    ExclusionRuleNotFound,
    InvalidExclusionRule,
)
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)
from financial_interpreter.modules.finance.rule_reapplication import (
    TransactionRuleReapplicationService,
)


def transaction(transaction_id: str, description: str, *, origin: str | None = None):
    return Transaction(
        id=transaction_id,
        source="fixture",
        account_id="account-1",
        occurred_on=date(2026, 9, 1),
        description=description,
        amount=Decimal("-10.00"),
        classification_origin=origin,
    )


def service(store: TransactionStore) -> ExclusionRuleManagementService:
    application = TransactionRuleApplicationService(store)
    reapplication = TransactionRuleReapplicationService(store, application)
    return ExclusionRuleManagementService(store, reapplication)


def test_exclusion_rule_lifecycle_reapplies_automatic_decisions(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert_many(
        [
            transaction("first", "Tarifa de conta"),
            transaction("second", "Compra comum"),
            transaction("manual", "Tarifa de conta pessoal", origin="manual"),
        ]
    )
    rules = service(store)

    created = rules.create(
        name="  Tarifas  ",
        conditions=(RuleCondition("contains", " tarifa "),),
    )
    assert created.rule.name == "Tarifas"
    assert created.affected == 1
    assert store.get("first").excluded
    assert not store.get("manual").excluded

    updated = rules.update(
        rules.get(created.rule.id),
        name="Compras comuns",
        conditions=(RuleCondition("contains", "compra comum"),),
    )
    assert updated.rule.id == created.rule.id
    assert updated.rule.enabled
    assert updated.affected == 2
    assert not store.get("first").excluded
    assert store.get("second").excluded
    assert not store.get("manual").excluded

    assert rules.delete(created.rule.id) == 1
    assert not store.get("second").excluded
    assert store.get("second").status == "pending"
    with pytest.raises(ExclusionRuleNotFound):
        rules.delete(created.rule.id)


def test_exclusion_rule_service_rejects_invalid_values_without_persisting(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    rules = service(store)

    with pytest.raises(InvalidExclusionRule, match="nome da regra"):
        rules.create(name=" ", conditions=(RuleCondition("contains", "fee"),))
    with pytest.raises(InvalidExclusionRule, match="condição válida"):
        rules.create(name="Válida", conditions=())
    with pytest.raises(InvalidExclusionRule, match="condição válida"):
        rules.create(name="Válida", conditions=(RuleCondition("invalid", "fee"),))
    assert store.list_exclusion_rules() == []


def test_exclusion_rule_routes_keep_create_update_delete_contract(tmp_path):
    database_path = tmp_path / "finance.sqlite3"
    store = TransactionStore(database_path)
    store.upsert_many(
        [
            transaction("first", "Tarifa de conta"),
            transaction("second", "Compra comum"),
            transaction("manual", "Tarifa escolhida manualmente"),
        ]
    )
    settings = Settings(database_path=database_path)
    with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
        app = create_app(
            store=store, secret_store=MemorySecretStore(), pluggy_connector=object()
        )

    with TestClient(app) as client:
        manually_excluded = client.post("/api/transactions/manual/exclude")
        assert manually_excluded.status_code == 200
        assert manually_excluded.json()["classification_origin"] == "manual"

        created_response = client.post(
            "/api/exclusion-rules",
            json={
                "name": "Tarifa",
                "conditions": [{"match_type": "contains", "pattern": "tarifa"}],
            },
        )
        assert created_response.status_code == 200
        created = created_response.json()
        rule_id = created["rule"]["id"]
        assert created["affected"] == 1
        assert store.get("manual").excluded
        assert store.get("manual").classification_origin == "manual"

        restored_response = client.post("/api/transactions/manual/restore")
        assert restored_response.status_code == 200
        assert restored_response.json()["classification_origin"] == "manual"
        assert not restored_response.json()["excluded"]

        unchanged_rule_response = client.put(
            f"/api/exclusion-rules/{rule_id}",
            json={
                "name": "Tarifa revisada",
                "conditions": [{"match_type": "contains", "pattern": "tarifa"}],
            },
        )
        assert unchanged_rule_response.status_code == 200
        assert unchanged_rule_response.json()["affected"] == 0
        assert not store.get("manual").excluded

        updated_response = client.put(
            f"/api/exclusion-rules/{rule_id}",
            json={
                "name": "Compra",
                "conditions": [{"match_type": "contains", "pattern": "compra comum"}],
            },
        )
        assert updated_response.status_code == 200
        assert updated_response.json()["rule"]["id"] == rule_id
        assert updated_response.json()["affected"] == 2
        assert not store.get("manual").excluded
        assert store.get("manual").classification_origin == "manual"

        assert client.get("/api/exclusion-rules").json()["items"][0]["id"] == rule_id
        assert client.delete(f"/api/exclusion-rules/{rule_id}").json() == {
            "status": "deleted",
            "affected": 1,
        }
        assert client.delete(f"/api/exclusion-rules/{rule_id}").status_code == 404
        assert (
            client.post(
                "/api/exclusion-rules", json={"name": "Vazia", "conditions": []}
            ).status_code
            == 400
        )
