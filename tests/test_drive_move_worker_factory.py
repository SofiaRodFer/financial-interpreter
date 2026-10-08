from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from financial_interpreter.infrastructure.postgres import drive_move_worker


def test_postgres_factory_composes_one_owner_without_starting_the_worker(monkeypatch):
    owner_id = uuid4()
    other_owner_id = uuid4()
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    calls = {}

    class Jobs:
        def __init__(self, database, resolved_owner):
            calls["jobs"] = (database, resolved_owner)

    class Approvals:
        def __init__(self, database, resolved_owner, *, clock):
            calls["approvals"] = (database, resolved_owner, clock())

        def is_current(self, command, *, now):
            calls["is_current"] = (command, now)
            return True

        def authorize_write(self, command, *, now):
            calls["authorize_write"] = (command, now)
            return True

    class Connections:
        def resolve(self, resolved_owner, target_id):
            calls["connection"] = (resolved_owner, target_id)
            return object()

    class Worker:
        def __init__(self, store, handlers, **options):
            self.store = store
            self.handlers = handlers
            self.options = options

    monkeypatch.setattr(drive_move_worker, "PostgresJobStore", Jobs)
    monkeypatch.setattr(drive_move_worker, "PostgresDriveMoveApprovalStore", Approvals)
    monkeypatch.setattr(drive_move_worker, "PersistedJobWorker", Worker)

    database = object()
    factory = drive_move_worker.PostgresDriveMoveWorkerFactory(
        database, Connections(), clock=lambda: now
    )
    worker = factory.create(
        str(owner_id), "synthetic-worker", lease_seconds=12, heartbeat_seconds=3
    )

    handler = worker.handlers["execute_plan"]
    command = object()
    assert calls["jobs"] == (database, owner_id)
    assert calls["approvals"] == (database, owner_id, now)
    assert worker.store is not None
    assert worker.options["worker_id"] == "synthetic-worker"
    assert worker.options["lease_seconds"] == 12
    assert worker.options["heartbeat_seconds"] == 3
    assert worker.options["job_kinds"] == {"execute_plan"}
    assert handler.approval_is_current(owner_id, command)
    assert not handler.approval_is_current(other_owner_id, command)
    assert calls["is_current"] == (command, now)
    assert handler.authorize_write(owner_id, command)
    assert not handler.authorize_write(other_owner_id, command)
    assert calls["authorize_write"] == (command, now)
    assert handler.target_for_owner(owner_id, "synthetic-target") is not None
    assert calls["connection"] == (owner_id, "synthetic-target")
