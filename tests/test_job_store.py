from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from financial_interpreter.infrastructure.database import DocumentsDatabase
from financial_interpreter.infrastructure.job_store import JobStore
from financial_interpreter.infrastructure.worker import PersistedJobWorker


def test_claim_can_be_scoped_to_a_subset_of_job_kinds():
    with TemporaryDirectory() as directory:
        database = DocumentsDatabase(Path(directory) / "documents.sqlite3")
        database.apply_migrations()
        jobs = JobStore(database)
        now = datetime(2026, 10, 8, 12, tzinfo=UTC)
        intake, _ = jobs.enqueue(
            "ingest_remote", {"intake_id": "synthetic"}, "intake:synthetic", now=now
        )
        move, _ = jobs.enqueue(
            "execute_plan", {"plan_id": "synthetic"}, "move:synthetic", now=now
        )

        claimed = jobs.claim("intake-worker", now=now, job_kinds={"ingest_remote"})

        assert claimed is not None
        assert claimed.id == intake.id
        assert claimed.kind == "ingest_remote"
        assert jobs.get(move.id).status == "queued"
        assert jobs.claim("empty-worker", now=now, job_kinds=set()) is None


def test_claim_rejects_unknown_or_malformed_job_kind_filters():
    with TemporaryDirectory() as directory:
        database = DocumentsDatabase(Path(directory) / "documents.sqlite3")
        database.apply_migrations()
        jobs = JobStore(database)
        now = datetime(2026, 10, 8, 12, tzinfo=UTC)

        with pytest.raises(ValueError, match="não permitido"):
            jobs.claim("worker", now=now, job_kinds={"unknown"})  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="coleção"):
            jobs.claim("worker", now=now, job_kinds="ingest_remote")  # type: ignore[arg-type]


def test_persisted_worker_never_claims_another_domain_queue():
    with TemporaryDirectory() as directory:
        database = DocumentsDatabase(Path(directory) / "documents.sqlite3")
        database.apply_migrations()
        jobs = JobStore(database)
        now = datetime(2026, 10, 8, 12, tzinfo=UTC)
        intake, _ = jobs.enqueue(
            "ingest_remote", {"intake_id": "synthetic"}, "intake:synthetic", now=now
        )
        move, _ = jobs.enqueue(
            "execute_plan", {"plan_id": "synthetic"}, "move:synthetic", now=now
        )
        handled: list[str] = []

        def ingest(job, _context):
            handled.append(job.id)

        worker = PersistedJobWorker(
            jobs,
            {"ingest_remote": ingest},
            worker_id="intake-worker",
            lease_seconds=10,
            heartbeat_seconds=3,
            clock=lambda: now,
            job_kinds={"ingest_remote"},
        )

        assert worker.run_once()
        assert handled == [intake.id]
        assert jobs.get(move.id).status == "queued"
