import asyncio
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification_rules import ExclusionRule
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)
from financial_interpreter.modules.finance.transaction_sync import (
    TransactionSyncService,
)


class SyncConnector:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls = 0

    async def sync(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def result(record: dict, **values):
    return SimpleNamespace(
        status="synchronized",
        records=[record],
        message="Importação concluída",
        **values,
    )


def transaction(transaction_id: str, source: str, description: str) -> Transaction:
    return Transaction(
        id=transaction_id,
        source=source,
        account_id="account-1",
        occurred_on=date(2026, 9, 1),
        description=description,
        amount=Decimal("-12.00"),
    )


def service(store: TransactionStore) -> TransactionSyncService:
    return TransactionSyncService(store, TransactionRuleApplicationService(store))


def test_official_sync_normalizes_applies_rules_and_replaces_fallback_source(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    store.upsert(transaction("legacy", "meu_pluggy", "Cópia antiga"))
    store.save_exclusion_rule(
        ExclusionRule.create(
            name="Tarifas",
            match_type="contains",
            pattern="tarifa",
        )
    )
    official = SyncConnector(
        result(
            {
                "id": "official-1",
                "date": "2026-09-01",
                "description": "Tarifa de conta",
                "amount": "12.00",
                "direction": "debit",
                "account_id": "account-1",
            },
            accounts=[
                {
                    "account_id": "account-1",
                    "source": "pluggy_api",
                    "api_name": "Conta corrente",
                    "currency": "BRL",
                }
            ],
            investments=[],
            account_investments=None,
            account_item_ids=None,
        )
    )
    fallback = SyncConnector(error=AssertionError("fallback não deve ser chamado"))

    summary = asyncio.run(service(store).sync(official, mode="api", fallback=fallback))

    assert summary.status == "synchronized"
    assert summary.count == 1
    assert summary.source == "api"
    assert summary.message == "Importação concluída"
    assert official.calls == 1
    assert fallback.calls == 0
    assert [item.id for item in store.list()] == ["official-1"]
    synced = store.get("official-1")
    assert synced.classification_origin == "exclusion_rule"
    assert synced.excluded
    assert store.list_accounts()[0]["api_name"] == "Conta corrente"


def test_api_failure_uses_browser_fallback_and_preserves_its_source(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    official = SyncConnector(error=RuntimeError("API indisponível"))
    browser = SyncConnector(
        result(
            {
                "id": "fallback-1",
                "date": "2026-09-02",
                "description": "Compra no comércio",
                "amount": "25.50",
                "direction": "debit",
                "account_id": "account-browser",
            }
        )
    )

    summary = asyncio.run(service(store).sync(official, mode="api", fallback=browser))

    assert summary.source == "browser"
    assert summary.count == 1
    assert "fallback" in summary.message
    assert official.calls == browser.calls == 1
    assert store.get("fallback-1").source == "meu_pluggy"


def test_browser_mode_does_not_retry_another_fallback(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    connector = SyncConnector(error=RuntimeError("Falha no Meu Pluggy"))
    forbidden = SyncConnector(result=SimpleNamespace(records=[]))

    with pytest.raises(RuntimeError, match="Falha no Meu Pluggy"):
        asyncio.run(service(store).sync(connector, mode="browser", fallback=forbidden))
    assert connector.calls == 1
    assert forbidden.calls == 0
