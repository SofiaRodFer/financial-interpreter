from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from financial_interpreter.infrastructure.pluggy_webhook_inbox import (
    SQLitePluggyWebhookInbox,
)
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.pluggy_webhook_processor import (
    PluggyWebhookProcessor,
)
from financial_interpreter.modules.finance.pluggy_webhook_worker import (
    PermanentPluggyWebhookError,
    PluggyWebhookWorker,
    RetryablePluggyWebhookError,
)
from financial_interpreter.modules.finance.pluggy_webhooks import (
    PluggyWebhookCommand,
    PluggyWebhookEvent,
)
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)
from financial_interpreter.modules.finance.transaction_source_presence import (
    TransactionSourcePresenceService,
)
from financial_interpreter.modules.finance.transaction_sync import (
    TransactionSyncService,
)

ITEM_ID = "00000000-0000-0000-0000-000000000001"
ACCOUNT_ID = "00000000-0000-0000-0000-000000000002"
TX_ONE = "00000000-0000-0000-0000-000000000003"
TX_TWO = "00000000-0000-0000-0000-000000000004"
EVENT_TIME = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)


class FakeIncrementalConnector:
    def __init__(self, *, by_ids=None, created=None):
        self.by_ids = list(by_ids or [])
        self.created = list(created or [])
        self.by_ids_calls = []
        self.created_calls = []

    async def fetch_transactions_by_ids(self, *, item_id, account_id, transaction_ids):
        self.by_ids_calls.append((item_id, account_id, tuple(transaction_ids)))
        return self.by_ids

    async def fetch_transactions_created_since(
        self, *, item_id, account_id, created_at_from
    ):
        self.created_calls.append((item_id, account_id, created_at_from))
        return self.created


class LeaseContext:
    def __init__(self):
        self.assertions = 0

    def assert_lease(self):
        self.assertions += 1


def record(transaction_id: str, *, account_id=ACCOUNT_ID, description="Conta"):
    return {
        "source": "pluggy_api",
        "external_id": f"pluggy-api:{transaction_id}",
        "account_id": account_id,
        "date": "2026-10-01",
        "description": description,
        "amount": "15.25",
        "direction": "debit",
        "status": "posted",
    }


def webhook_event(
    event_type="transactions/updated",
    *,
    transaction_ids=(TX_ONE,),
    created_at_from=None,
    item_id=ITEM_ID,
    account_id=ACCOUNT_ID,
):
    return PluggyWebhookEvent(
        id="row-1",
        application_id="synthetic-app",
        event_id="event-1",
        event_type=event_type,
        payload_hash="synthetic-hash",
        item_id=item_id,
        account_id=account_id,
        created_at_from=created_at_from,
        transaction_ids=tuple(transaction_ids),
        status="processing",
        attempts=1,
        available_at=EVENT_TIME,
        lease_owner="worker-1",
        lease_expires_at=None,
        received_at=EVENT_TIME,
        processed_at=None,
        last_error=None,
    )


def make_processor(store, connector):
    return PluggyWebhookProcessor(
        connector,
        TransactionSyncService(store, TransactionRuleApplicationService(store)),
        TransactionSourcePresenceService(store),
        allowed_item_ids=(ITEM_ID,),
    )


def pluggy_transaction(transaction_id, *, description="Antiga descrição"):
    return Transaction(
        id=f"stable-row-{transaction_id}",
        source="pluggy_api",
        account_id=ACCOUNT_ID,
        occurred_on=datetime(2026, 10, 1, tzinfo=UTC).date(),
        description=description,
        amount=Decimal("-15.25"),
        external_id=f"pluggy-api:{transaction_id}",
        classification_origin="manual",
        expense_category="Despesas fixas",
        transaction_category="Moradia",
        transaction_subcategory="Contas",
    )


@pytest.mark.parametrize(
    ("event", "connector_method"),
    [
        (
            webhook_event(
                "transactions/created",
                transaction_ids=(),
                created_at_from="2026-10-01T00:00:00.000Z",
            ),
            "created",
        ),
        (webhook_event("transactions/updated"), "updated"),
    ],
)
def test_created_and_updated_events_share_normalization_and_keep_local_state(
    tmp_path, event, connector_method
):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    existing = pluggy_transaction(TX_ONE)
    store.upsert(existing)
    fallback = replace(
        existing,
        id="fallback-row",
        source="meu_pluggy",
        external_id="meu-pluggy:fallback",
        account_id="fallback-account",
    )
    store.upsert(fallback)
    provider_record = record(TX_ONE, description="Descrição atualizada")
    connector = FakeIncrementalConnector(
        by_ids=[provider_record] if connector_method == "updated" else [],
        created=[provider_record] if connector_method == "created" else [],
    )
    processor = make_processor(store, connector)
    context = LeaseContext()

    asyncio.run(processor.process(event, context))

    updated = store.get(existing.id)
    assert updated.description == "Descrição atualizada"
    assert updated.classification_origin == "manual"
    assert updated.expense_category == "Despesas fixas"
    assert store.get("fallback-row") is not None
    assert context.assertions == 1
    if connector_method == "created":
        assert connector.created_calls == [
            (ITEM_ID, ACCOUNT_ID, "2026-10-01T00:00:00.000Z")
        ]
    else:
        assert connector.by_ids_calls == [(ITEM_ID, ACCOUNT_ID, (TX_ONE,))]


def test_deleted_event_tombstones_only_ids_missing_from_successful_current_lookup(
    tmp_path,
):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    present = pluggy_transaction(TX_ONE)
    missing = pluggy_transaction(TX_TWO)
    store.upsert_many([present, missing])
    connector = FakeIncrementalConnector(by_ids=[record(TX_ONE)])
    processor = make_processor(store, connector)

    asyncio.run(
        processor.process(
            webhook_event(
                "transactions/deleted", transaction_ids=(TX_ONE, TX_TWO)
            ),
            LeaseContext(),
        )
    )

    assert store.get(present.id).source_deleted_at is None
    deleted = store.get(missing.id)
    assert deleted.source_deleted_at is not None
    assert deleted.source_deletion_event_id == "event-1"
    assert deleted.classification_origin == "manual"
    assert deleted.expense_category == "Despesas fixas"


def test_updated_event_retries_when_provider_does_not_return_every_requested_id(
    tmp_path,
):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    connector = FakeIncrementalConnector(by_ids=[])
    processor = make_processor(store, connector)

    with pytest.raises(RetryablePluggyWebhookError, match="ids_not_returned"):
        asyncio.run(processor.process(webhook_event(), LeaseContext()))
    assert store.list(include_source_deleted=True) == []


def test_processor_fails_closed_for_unconfigured_item_and_wrong_account(tmp_path):
    store = TransactionStore(tmp_path / "finance.sqlite3")
    connector = FakeIncrementalConnector(by_ids=[record(TX_ONE, account_id=TX_TWO)])
    processor = make_processor(store, connector)
    context = LeaseContext()

    with pytest.raises(PermanentPluggyWebhookError, match="item_not_allowlisted"):
        asyncio.run(
            processor.process(webhook_event(item_id=TX_TWO), context)
        )
    assert connector.by_ids_calls == []

    with pytest.raises(PermanentPluggyWebhookError, match="account_mismatch"):
        asyncio.run(processor.process(webhook_event(), context))
    assert store.list(include_source_deleted=True) == []


def test_durable_worker_runs_processor_and_marks_event_processed(tmp_path):
    path = tmp_path / "finance.sqlite3"
    store = TransactionStore(path)
    inbox = SQLitePluggyWebhookInbox(path)
    command = PluggyWebhookCommand(
        event_id="event-worker-1",
        event_type="transactions/created",
        item_id=ITEM_ID,
        account_id=ACCOUNT_ID,
        created_at_from="2026-10-01T00:00:00.000Z",
    )
    inbox.accept("synthetic-app", command, now=EVENT_TIME)
    connector = FakeIncrementalConnector(created=[record(TX_ONE)])
    processor = make_processor(store, connector)
    worker = PluggyWebhookWorker(
        inbox,
        processor,
        worker_id="processor-test-worker",
        clock=lambda: EVENT_TIME,
    )

    assert worker.run_once() is True
    assert inbox.get("synthetic-app", command.event_id).status == "processed"
    assert len(store.list()) == 1
