from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from financial_interpreter.infrastructure.postgres import document_intake_worker
from financial_interpreter.modules.authentication import AuthenticatedPrincipal
from financial_interpreter.modules.documents.remote_ingest_jobs import (
    RemoteDocumentIngestJobHandler,
)


def test_factory_scopes_receipts_service_and_claims_only_remote_intake_jobs(
    monkeypatch,
):
    owner_id = uuid4()
    now = datetime(2026, 10, 8, 12, tzinfo=UTC)
    calls = {}

    class Receipts:
        def __init__(self, database, resolved_owner, *, clock):
            calls["receipts"] = (database, resolved_owner, clock())

    class Jobs:
        def __init__(self, database, resolved_owner):
            calls["jobs"] = (database, resolved_owner)

    class Services:
        def document_service(self, principal):
            calls["principal"] = principal
            return object()

    class Worker:
        def __init__(self, store, handlers, **options):
            self.store = store
            self.handlers = handlers
            self.options = options

    monkeypatch.setattr(document_intake_worker, "PostgresDocumentIntakeStore", Receipts)
    monkeypatch.setattr(document_intake_worker, "PostgresJobStore", Jobs)
    monkeypatch.setattr(document_intake_worker, "PersistedJobWorker", Worker)

    database = object()
    staging = object()
    factory = document_intake_worker.PostgresDocumentIntakeWorkerFactory(
        database, staging, Services(), clock=lambda: now
    )
    worker = factory.create(str(owner_id), "synthetic-intake-worker")

    assert calls["receipts"] == (database, owner_id, now)
    assert calls["jobs"] == (database, owner_id)
    assert calls["principal"] == AuthenticatedPrincipal(owner_id)
    assert worker.options["worker_id"] == "synthetic-intake-worker"
    assert worker.options["job_kinds"] == {"ingest_remote"}
    assert isinstance(worker.handlers["ingest_remote"], RemoteDocumentIngestJobHandler)


def test_factory_rejects_untrusted_owner_identifier():
    factory = document_intake_worker.PostgresDocumentIntakeWorkerFactory(
        object(), object(), object()
    )

    try:
        factory.create("not-an-owner", "worker")
    except ValueError as error:
        assert "UUID" in str(error)
    else:
        raise AssertionError("owner inválido foi aceito")
