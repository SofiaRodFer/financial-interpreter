from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from financial_interpreter.infrastructure.pluggy_webhook_inbox import (
    SQLitePluggyWebhookInbox,
)
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.pluggy_webhook_worker import (
    PermanentPluggyWebhookError,
    PluggyWebhookWorker,
    RetryablePluggyWebhookError,
)
from financial_interpreter.modules.finance.pluggy_webhooks import (
    PluggyWebhookAuthenticationError,
    PluggyWebhookConfigurationError,
    PluggyWebhookConflict,
    PluggyWebhookError,
    PluggyWebhookInboxService,
    PluggyWebhookLeaseLost,
    PluggyWebhookParser,
)

ITEM_ID = "00000000-0000-0000-0000-000000000001"
ACCOUNT_ID = "00000000-0000-0000-0000-000000000002"
TRANSACTION_ID = "00000000-0000-0000-0000-000000000003"
EVENT_TIME = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)


def database(tmp_path):
    path = tmp_path / "financial.sqlite3"
    TransactionStore(path)
    return path, SQLitePluggyWebhookInbox(path)


def webhook_body(
    event_type="transactions/updated",
    *,
    event_id="event-synthetic-1",
    transaction_ids=None,
):
    payload = {
        "event": event_type,
        "eventId": event_id,
        "itemId": ITEM_ID,
        "accountId": ACCOUNT_ID,
    }
    if event_type == "transactions/created":
        payload["transactionsCreatedAtFrom"] = "2026-10-06T09:30:00-03:00"
    elif transaction_ids is None:
        payload["transactionIds"] = [TRANSACTION_ID]
    else:
        payload["transactionIds"] = transaction_ids
    return json.dumps(payload).encode("utf-8")


def inbox_service(inbox, allowed_item_ids=(ITEM_ID,)):
    return PluggyWebhookInboxService(inbox, allowed_item_ids=allowed_item_ids)


def accept(service, body=None, *, event_type="transactions/updated", event_id="event-synthetic-1", now=EVENT_TIME):
    return service.receive(
        body or webhook_body(event_type, event_id=event_id),
        supplied_secret="synthetic-header-key",
        expected_secret="synthetic-header-key",
        application_id="local-test-app",
        now=now,
    )


def test_inbox_persists_only_minimal_typed_payload_and_deduplicates(tmp_path):
    path, inbox = database(tmp_path)
    service = inbox_service(inbox)
    body = webhook_body("transactions/created")

    first = accept(service, body, event_type="transactions/created")
    repeated = accept(service, body, event_type="transactions/created", now=EVENT_TIME + timedelta(seconds=1))

    assert first.inserted is True
    assert first.event.status == "pending"
    assert first.event.created_at_from == "2026-10-06T12:30:00.000Z"
    assert first.event.transaction_ids == ()
    assert repeated.inserted is False
    assert repeated.event.id == first.event.id
    assert inbox.get("local-test-app", first.event.event_id) == first.event

    with TransactionStore(path)._connect() as connection:
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(pluggy_webhook_events)"
            ).fetchall()
        }
        stored = connection.execute(
            "SELECT transaction_ids_json FROM pluggy_webhook_events WHERE id=?",
            (first.event.id,),
        ).fetchone()
    assert "payload_json" not in columns
    assert json.loads(stored["transaction_ids_json"]) == []


def test_adding_inbox_tables_to_an_existing_financial_database_keeps_backup(tmp_path):
    path, _inbox = database(tmp_path)
    with TransactionStore(path)._connect() as connection:
        connection.execute("DROP TABLE pluggy_webhook_attempts")
        connection.execute("DROP TABLE pluggy_webhook_events")

    TransactionStore(path)

    assert path.with_name("financial.sqlite3.pre-migration.bak").is_file()
    with TransactionStore(path)._connect() as connection:
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pluggy_webhook_events'"
        ).fetchone()


def test_updated_events_dedupe_ids_and_unknown_events_are_durably_ignored(tmp_path):
    _path, inbox = database(tmp_path)
    service = inbox_service(inbox)
    body = webhook_body(
        "transactions/updated",
        transaction_ids=[TRANSACTION_ID, TRANSACTION_ID.upper()],
    )
    parsed = PluggyWebhookParser().parse(body)
    assert parsed.transaction_ids == (TRANSACTION_ID,)

    accepted = accept(service, body)
    assert accepted.event.transaction_ids == (TRANSACTION_ID,)
    assert accepted.event.status == "pending"

    unknown = accept(
        service,
        json.dumps({"event": "item/updated", "eventId": "event-unknown"}).encode(),
        event_id="event-unknown",
    )
    assert unknown.inserted is True
    assert unknown.event.status == "ignored"
    assert inbox.claim("worker", now=EVENT_TIME) is not None
    assert inbox.claim("worker", now=EVENT_TIME) is None
    assert inbox.get("local-test-app", "event-unknown").status == "ignored"


def test_authentication_and_item_allowlist_fail_before_persisting(tmp_path):
    _path, inbox = database(tmp_path)
    service = inbox_service(inbox)
    body = webhook_body()

    with pytest.raises(PluggyWebhookConfigurationError):
        service.receive(
            body,
            supplied_secret="synthetic-header-key",
            expected_secret=None,
            application_id="local-test-app",
        )
    for supplied in (None, "wrong synthetic key"):
        with pytest.raises(PluggyWebhookAuthenticationError):
            service.receive(
                body,
                supplied_secret=supplied,
                expected_secret="synthetic-header-key",
                application_id="local-test-app",
            )
    denied = inbox_service(inbox, allowed_item_ids=("00000000-0000-0000-0000-000000000099",))
    with pytest.raises(PluggyWebhookError, match="Item"):
        accept(denied, body)

    assert inbox.get("local-test-app", "event-synthetic-1") is None


def test_parser_rejects_invalid_json_oversize_ids_and_naive_created_timestamp(tmp_path):
    parser = PluggyWebhookParser()
    with pytest.raises(PluggyWebhookError, match="JSON"):
        parser.parse(b"not json")
    with pytest.raises(PluggyWebhookError, match="limite"):
        parser.parse(b" " * (64 * 1024 + 1))
    with pytest.raises(PluggyWebhookError, match="ID inválido"):
        parser.parse(
            webhook_body("transactions/deleted", transaction_ids=["not-a-uuid"])
        )

    created = json.loads(webhook_body("transactions/created"))
    created["transactionsCreatedAtFrom"] = "2026-10-06T09:30:00"
    with pytest.raises(PluggyWebhookError, match="fuso horário"):
        parser.parse(json.dumps(created).encode())


def test_same_event_id_with_different_normalized_content_is_a_conflict(tmp_path):
    _path, inbox = database(tmp_path)
    service = inbox_service(inbox)
    accept(service)
    changed = webhook_body(
        "transactions/updated",
        transaction_ids=["00000000-0000-0000-0000-000000000004"],
    )

    with pytest.raises(PluggyWebhookConflict):
        accept(service, changed)
    assert inbox.get("local-test-app", "event-synthetic-1").transaction_ids == (
        TRANSACTION_ID,
    )


def test_concurrent_duplicate_deliveries_create_one_inbox_record(tmp_path):
    _path, inbox = database(tmp_path)
    service = inbox_service(inbox)
    body = webhook_body()

    def submit(_index):
        return accept(service, body).inserted

    with ThreadPoolExecutor(max_workers=8) as executor:
        inserted = list(executor.map(submit, range(8)))

    assert sum(inserted) == 1
    assert inbox.get("local-test-app", "event-synthetic-1") is not None


def test_expired_lease_is_fenced_when_another_worker_reclaims_event(tmp_path):
    _path, inbox = database(tmp_path)
    service = inbox_service(inbox)
    accept(service)
    first = inbox.claim("worker-one", now=EVENT_TIME, lease_seconds=10)
    reclaimed = inbox.claim(
        "worker-two",
        now=EVENT_TIME + timedelta(seconds=11),
        lease_seconds=10,
    )

    assert first is not None and reclaimed is not None
    assert reclaimed.attempts == 2
    assert inbox.attempt_history(first.id)[0]["outcome"] == "lease_expired"
    with pytest.raises(PluggyWebhookLeaseLost):
        inbox.complete(first, now=EVENT_TIME + timedelta(seconds=12))
    inbox.complete(reclaimed, now=EVENT_TIME + timedelta(seconds=12))
    final = inbox.get("local-test-app", "event-synthetic-1")
    assert final.status == "processed"
    assert final.attempts == 2
    assert inbox.attempt_history(final.id)[1]["outcome"] == "succeeded"


def test_retry_schedule_is_durable_and_attempt_limit_moves_event_to_dead(tmp_path):
    _path, inbox = database(tmp_path)
    service = inbox_service(inbox)
    accept(service)
    first = inbox.claim("worker", now=EVENT_TIME, max_attempts=2)
    assert first is not None
    assert (
        inbox.fail(
            first,
            "temporary provider timeout",
            retryable=True,
            retry_after_seconds=5,
            now=EVENT_TIME + timedelta(seconds=1),
            max_attempts=2,
        )
        == "retry"
    )
    assert inbox.claim("worker", now=EVENT_TIME + timedelta(seconds=5)) is None
    second = inbox.claim("worker", now=EVENT_TIME + timedelta(seconds=6), max_attempts=2)
    assert second is not None and second.attempts == 2
    assert (
        inbox.fail(
            second,
            "permanent / sanitized",
            retryable=True,
            retry_after_seconds=5,
            now=EVENT_TIME + timedelta(seconds=7),
            max_attempts=2,
        )
        == "dead"
    )
    final = inbox.get("local-test-app", "event-synthetic-1")
    assert final.status == "dead"
    assert final.last_error == "permanent_sanitized"
    assert [entry["outcome"] for entry in inbox.attempt_history(final.id)] == [
        "retry_wait",
        "dead",
    ]


def test_worker_runs_injected_handler_and_marks_event_processed(tmp_path):
    _path, inbox = database(tmp_path)
    accept(inbox_service(inbox))
    handled = []

    def handler(event, context):
        context.assert_lease()
        handled.append(event.event_id)

    worker = PluggyWebhookWorker(
        inbox,
        handler,
        worker_id="synthetic-worker",
        clock=lambda: EVENT_TIME,
    )

    assert worker.run_once() is True
    assert worker.run_once() is False
    assert handled == ["event-synthetic-1"]
    assert inbox.get("local-test-app", "event-synthetic-1").status == "processed"


def test_worker_retries_safe_provider_errors_then_dead_letters_permanent_errors(tmp_path):
    _path, inbox = database(tmp_path)
    accept(inbox_service(inbox))
    now = [EVENT_TIME]
    calls = []

    def handler(_event, _context):
        calls.append(1)
        if len(calls) == 1:
            raise RetryablePluggyWebhookError("provider_timeout", retry_after_seconds=0)
        raise PermanentPluggyWebhookError("event_account_not_configured")

    worker = PluggyWebhookWorker(
        inbox,
        handler,
        worker_id="synthetic-worker",
        max_attempts=3,
        clock=lambda: now[0],
    )
    assert worker.run_once() is True
    assert inbox.get("local-test-app", "event-synthetic-1").status == "retry"
    assert worker.run_once() is True
    final = inbox.get("local-test-app", "event-synthetic-1")
    assert final.status == "dead"
    assert final.last_error == "event_account_not_configured"
    assert [entry["outcome"] for entry in inbox.attempt_history(final.id)] == [
        "retry_wait",
        "dead",
    ]


def test_worker_logs_only_safe_error_type_not_exception_content(tmp_path, caplog):
    _path, inbox = database(tmp_path)
    accept(inbox_service(inbox))

    def handler(_event, _context):
        raise RuntimeError("synthetic financial payload must not enter logs")

    worker = PluggyWebhookWorker(
        inbox,
        handler,
        worker_id="synthetic-worker",
        clock=lambda: EVENT_TIME,
    )
    with caplog.at_level(logging.ERROR, logger="financial_interpreter.modules.finance.pluggy_webhook_worker"):
        worker.run_once()

    assert "synthetic financial payload" not in caplog.text
    assert "handler_error:RuntimeError" in caplog.text
    assert inbox.get("local-test-app", "event-synthetic-1").last_error == "handler_error:RuntimeError"
