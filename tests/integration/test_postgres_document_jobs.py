from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from dotenv import dotenv_values

from financial_interpreter.connectors.google_drive_blob_store import (
    _BLOB_HASH_PROPERTY,
    DriveStoredBlob,
)
from financial_interpreter.infrastructure.job_store import (
    JobIdempotencyConflict,
)
from financial_interpreter.infrastructure.postgres.drive_move_approvals import (
    DriveMoveApprovalConflict,
    PostgresDriveMoveApprovalStore,
)
from financial_interpreter.infrastructure.postgres.drive_move_plans import (
    PostgresDriveMovePlanStore,
)
from financial_interpreter.infrastructure.postgres.drive_move_worker import (
    PostgresDriveMoveWorkerFactory,
)
from financial_interpreter.infrastructure.postgres.job_store import PostgresJobStore
from financial_interpreter.infrastructure.postgres.session import PostgresDatabase
from financial_interpreter.infrastructure.worker import PersistedJobWorker
from financial_interpreter.modules.documents.drive_move_jobs import (
    ApprovedDriveMove,
)
from financial_interpreter.modules.documents.drive_move_plans import DriveMovePlanItem
from financial_interpreter.modules.documents.drive_move_service import (
    ResolvedDriveMoveTarget,
)

pytestmark = pytest.mark.integration


class _SyntheticRequest:
    def __init__(self, response):
        self.response = response

    def execute(self):
        return dict(self.response) if isinstance(self.response, dict) else self.response


class _SyntheticDriveFiles:
    def __init__(self, root_id, blob):
        self.items = {
            root_id: {
                "id": root_id,
                "name": "Synthetic test root",
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [],
                "capabilities": {"canAddChildren": True},
                "trashed": False,
            },
            blob.file_id: {
                "id": blob.file_id,
                "name": blob.name,
                "mimeType": blob.detected_mime,
                "parents": [root_id],
                "size": str(blob.size_bytes),
                "appProperties": {_BLOB_HASH_PROPERTY: blob.sha256},
                "capabilities": {"canMoveItemWithinDrive": True},
                "trashed": False,
            },
        }
        self.created_folders = []
        self.updates = []

    def get(self, **kwargs):
        return _SyntheticRequest(self.items[kwargs["fileId"]])

    def list(self, **kwargs):
        parent_match = re.search(r"'([^']+)' in parents", kwargs["q"])
        name_match = re.search(r"name = '((?:\\'|[^'])*)'", kwargs["q"])
        parent_id = parent_match.group(1) if parent_match else None
        name = name_match.group(1).replace("\\'", "'") if name_match else None
        folders = [
            item
            for item in self.items.values()
            if item.get("parents") == [parent_id]
            and item.get("name") == name
            and item.get("mimeType") == "application/vnd.google-apps.folder"
            and item.get("trashed") is not True
        ]
        return _SyntheticRequest({"files": folders})

    def create(self, **kwargs):
        self.created_folders.append(kwargs)
        folder_id = f"synthetic-destination-{len(self.created_folders)}"
        folder = {
            "id": folder_id,
            **kwargs["body"],
            "capabilities": {"canAddChildren": True},
            "trashed": False,
        }
        self.items[folder_id] = folder
        return _SyntheticRequest(folder)

    def update(self, **kwargs):
        self.updates.append(kwargs)
        item = self.items[kwargs["fileId"]]
        if kwargs.get("addParents"):
            item["parents"] = [kwargs["addParents"]]
        if kwargs.get("body"):
            item.update(kwargs["body"])
        return _SyntheticRequest(item)


class _SyntheticDrive:
    def __init__(self, root_id, blob):
        self.files_resource = _SyntheticDriveFiles(root_id, blob)

    def files(self):
        return self.files_resource


def _documents_database() -> PostgresDatabase:
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )
    env_file = Path(os.environ.get("FINANCIAL_INTERPRETER_ENV_FILE", ".env"))
    dsn = os.environ.get("DOCUMENTS_POSTGRES_TEST_DSN")
    if not dsn and env_file.is_file():
        dsn = dotenv_values(env_file).get("DOCUMENTS_POSTGRES_TEST_DSN")
    if not dsn:
        pytest.skip("DOCUMENTS_POSTGRES_TEST_DSN is not configured")
    return PostgresDatabase(dsn)


def test_postgres_document_job_store_lifecycle_is_owner_scoped_and_concurrent():
    database = _documents_database()
    owner_id = uuid4()
    other_owner_id = uuid4()
    store = PostgresJobStore(database, owner_id)
    now = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)
    ids: list[str] = []

    def cleanup() -> None:
        if not ids:
            return
        with database.owner_transaction(owner_id) as connection:
            connection.execute(
                """DELETE FROM docstore.audit_events
                   WHERE owner_id=%s AND entity_type='job' AND entity_id=ANY(%s)""",
                (owner_id, ids),
            )
            connection.execute(
                "DELETE FROM docstore.job_attempts WHERE owner_id=%s AND job_id=ANY(%s)",
                (owner_id, ids),
            )
            connection.execute(
                "DELETE FROM docstore.jobs WHERE owner_id=%s AND id=ANY(%s)",
                (owner_id, ids),
            )

    try:
        remote_job, _ = store.enqueue(
            "ingest_remote",
            {"intake_id": str(uuid4())},
            f"synthetic-intake-{uuid4().hex}",
            now=now,
        )
        ids.append(remote_job.id)
        first, created = store.enqueue(
            "extract",
            {"document_id": f"synthetic-{uuid4().hex}"},
            f"synthetic-idempotency-{uuid4().hex}",
            now=now,
        )
        ids.append(first.id)
        assert created
        repeated, created_again = store.enqueue(
            "extract", first.payload, first.idempotency_key, now=now
        )
        assert repeated == first
        assert not created_again
        with pytest.raises(JobIdempotencyConflict):
            store.enqueue(
                "extract",
                {"document_id": "different-synthetic-document"},
                first.idempotency_key,
                now=now,
            )

        claimed = store.claim(
            "synthetic-worker-a",
            now=now,
            lease_seconds=10,
            job_kinds={"extract"},
        )
        assert claimed is not None and claimed.id == first.id
        assert store.get(remote_job.id).status == "queued"
        assert store.cancel(remote_job.id)
        assert store.heartbeat(
            claimed, now=now + timedelta(seconds=5), lease_seconds=10
        )
        store.succeed(claimed, now=now + timedelta(seconds=6))
        assert store.get(first.id).status == "succeeded"

        retry_job, _ = store.enqueue(
            "classify",
            {"document_id": f"synthetic-{uuid4().hex}"},
            f"synthetic-idempotency-{uuid4().hex}",
            now=now,
        )
        ids.append(retry_job.id)
        retry_claim = store.claim("synthetic-worker-b", now=now)
        assert retry_claim is not None and retry_claim.id == retry_job.id
        assert (
            store.fail(retry_claim, "synthetic_error", retryable=False, now=now)
            == "failed"
        )
        manually_retried = store.retry_manual(
            retry_job.id,
            actor="synthetic-test",
            expected_status="failed",
            now=now + timedelta(seconds=1),
        )
        assert manually_retried.status == "queued"
        assert manually_retried.retry_cycle == 1
        second_claim = store.claim(
            "synthetic-worker-c", now=now + timedelta(seconds=1), max_attempts=1
        )
        assert second_claim is not None and second_claim.id == retry_job.id
        assert (
            store.fail(
                second_claim,
                "synthetic_retryable",
                retryable=True,
                now=now + timedelta(seconds=1),
                max_attempts=1,
            )
            == "needs_attention"
        )
        second_manual_retry = store.retry_manual(
            retry_job.id,
            actor="synthetic-test",
            expected_status="needs_attention",
            now=now + timedelta(seconds=2),
        )
        assert second_manual_retry.retry_cycle == 2
        assert store.cancel(retry_job.id)

        expiring_job, _ = store.enqueue(
            "scan_drive",
            {"root_id": f"synthetic-root-{uuid4().hex}"},
            f"synthetic-idempotency-{uuid4().hex}",
            now=now,
        )
        ids.append(expiring_job.id)
        expired = store.claim("synthetic-worker-old", now=now, lease_seconds=1)
        assert expired is not None and expired.id == expiring_job.id
        reclaimed = store.claim(
            "synthetic-worker-new", now=now + timedelta(seconds=2), lease_seconds=10
        )
        assert reclaimed is not None and reclaimed.id == expiring_job.id
        assert reclaimed.attempts == 2
        store.succeed(reclaimed, now=now + timedelta(seconds=3))

        cancelled_job, _ = store.enqueue(
            "backup",
            {"backup_id": f"synthetic-{uuid4().hex}"},
            f"synthetic-idempotency-{uuid4().hex}",
            now=now,
        )
        ids.append(cancelled_job.id)
        assert store.cancel(cancelled_job.id)
        assert store.get(cancelled_job.id).status == "cancelled"
        assert PostgresJobStore(database, other_owner_id).get(first.id) is None

        concurrent_jobs = [
            store.enqueue(
                "extract",
                {"document_id": f"synthetic-{uuid4().hex}"},
                f"synthetic-idempotency-{uuid4().hex}",
                now=now,
            )[0]
            for _ in range(2)
        ]
        ids.extend(job.id for job in concurrent_jobs)
        barrier = Barrier(2)

        def concurrent_claim(worker: str):
            barrier.wait(timeout=5)
            return store.claim(worker, now=now)

        with ThreadPoolExecutor(max_workers=2) as executor:
            claims = list(
                executor.map(
                    concurrent_claim, ("synthetic-worker-x", "synthetic-worker-y")
                )
            )
        assert all(claim is not None for claim in claims)
        assert {claim.id for claim in claims} == {job.id for job in concurrent_jobs}

        worker_job, _ = store.enqueue(
            "extract",
            {"document_id": f"synthetic-{uuid4().hex}"},
            f"synthetic-idempotency-{uuid4().hex}",
            now=now,
        )
        ids.append(worker_job.id)
        completed: list[str] = []

        def handler(job, context) -> None:
            context.assert_lease()
            completed.append(job.id)

        worker = PersistedJobWorker(
            store,
            {"extract": handler},
            worker_id="synthetic-hosted-worker",
            lease_seconds=10,
            heartbeat_seconds=3,
            idle_seconds=0.01,
            clock=lambda: now,
        )
        assert worker.run_once()
        assert completed == [worker_job.id]
        assert store.get(worker_job.id).status == "succeeded"

        document_id = f"synthetic-document-{uuid4().hex}"
        blob_id = f"synthetic-blob-{uuid4().hex}"
        file_id = f"synthetic-file-{uuid4().hex}"
        drive_move = ApprovedDriveMove(
            plan_id=str(uuid4()),
            plan_item_id=str(uuid4()),
            approval_id=str(uuid4()),
            approved_by=str(owner_id),
            approved_at=now,
            approval_expires_at=now + timedelta(hours=1),
            document_id=document_id,
            document_revision=2,
            target_id=f"synthetic-target-{uuid4().hex}",
            drive_connection_id="synthetic-drive-connection",
            root_folder_id="synthetic-test-root",
            expected_source_folder_id="synthetic-test-root",
            target_path=("Contas", "Energia", "2026", "09"),
            blob=DriveStoredBlob(
                sha256="a" * 64,
                size_bytes=17,
                detected_mime="application/pdf",
                storage_key=f"gdrive:{file_id}",
                file_id=file_id,
                name="synthetic-document.pdf",
                created=False,
            ),
        )
        with database.owner_transaction(owner_id) as connection:
            connection.execute(
                """INSERT INTO docstore.document_blobs
                   (owner_id,id,sha256,size_bytes,detected_mime,storage_key,created_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (
                    owner_id,
                    blob_id,
                    drive_move.blob.sha256,
                    drive_move.blob.size_bytes,
                    drive_move.blob.detected_mime,
                    drive_move.blob.storage_key,
                    now.isoformat(),
                ),
            )
            connection.execute(
                """INSERT INTO docstore.documents
                   (owner_id,id,blob_id,primary_original_name,current_revision,
                    ingest_state,extraction_state,created_at,updated_at)
                   VALUES (%s,%s,%s,%s,%s,'stored','succeeded',%s,%s)""",
                (
                    owner_id,
                    document_id,
                    blob_id,
                    drive_move.blob.name,
                    drive_move.document_revision,
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            connection.execute(
                """INSERT INTO docstore.document_revisions
                   (owner_id,document_id,revision,values_json,field_origins_json,
                    actor,reason,created_at)
                   VALUES (%s,%s,%s,'{}'::jsonb,'{}'::jsonb,'synthetic-test',
                           'synthetic approval test',%s)""",
                (owner_id, document_id, drive_move.document_revision, now.isoformat()),
            )

        plan_item = DriveMovePlanItem(
            plan_id=drive_move.plan_id,
            plan_item_id=drive_move.plan_item_id,
            created_by=str(owner_id),
            created_at=now,
            expires_at=now + timedelta(hours=2),
            document_id=drive_move.document_id,
            document_revision=drive_move.document_revision,
            target_id=drive_move.target_id,
            drive_connection_id=drive_move.drive_connection_id,
            root_folder_id=drive_move.root_folder_id,
            expected_source_folder_id=drive_move.expected_source_folder_id,
            target_path=drive_move.target_path,
            blob=drive_move.blob,
        )
        approvals = PostgresDriveMoveApprovalStore(
            database, owner_id, clock=lambda: now
        )
        with pytest.raises(DriveMoveApprovalConflict, match="prévia persistida"):
            approvals.approve_and_enqueue(drive_move, now=now)

        plans = PostgresDriveMovePlanStore(database, owner_id, clock=lambda: now)
        persisted_plan, plan_created = plans.create(plan_item, now=now)
        assert plan_created and persisted_plan == plan_item
        repeated_plan, repeated_plan_created = plans.create(plan_item, now=now)
        assert not repeated_plan_created and repeated_plan == plan_item
        assert plans.get(plan_item.plan_id, plan_item.plan_item_id) == plan_item
        assert (
            PostgresDriveMovePlanStore(database, other_owner_id).get(
                plan_item.plan_id, plan_item.plan_item_id
            )
            is None
        )
        with database.owner_transaction(owner_id) as connection:
            privileges = connection.execute(
                """SELECT to_regclass('docstore.drive_move_plans') IS NOT NULL,
                          has_table_privilege(current_user,
                              'docstore.drive_move_plans','SELECT'),
                          has_table_privilege(current_user,
                              'docstore.drive_move_plans','INSERT'),
                          has_table_privilege(current_user,
                              'docstore.drive_move_plans','UPDATE'),
                          has_table_privilege(current_user,
                              'docstore.drive_move_plans','DELETE')"""
            ).fetchone()
        assert privileges == (True, True, True, False, False)

        drive_job, drive_job_created = approvals.approve_and_enqueue(
            drive_move, now=now
        )
        ids.append(drive_job.id)
        assert drive_job_created
        repeated_job, repeated_created = approvals.approve_and_enqueue(
            drive_move, now=now
        )
        assert repeated_job.id == drive_job.id
        assert not repeated_created
        assert approvals.is_current(drive_move, now=now)
        assert not approvals.authorize_write(
            drive_move, now=drive_move.approval_expires_at + timedelta(seconds=1)
        )
        assert approvals.authorize_write(drive_move, now=now)
        assert approvals.is_current(
            drive_move, now=drive_move.approval_expires_at + timedelta(seconds=1)
        )
        assert PostgresJobStore(database, other_owner_id).get(drive_job.id) is None
        with database.owner_transaction(other_owner_id) as connection:
            assert not connection.execute(
                """SELECT EXISTS (
                       SELECT 1 FROM docstore.drive_move_approvals
                       WHERE owner_id=%s AND id=%s
                   )""",
                (owner_id, drive_move.approval_id),
            ).fetchone()[0]
        synthetic_drive = _SyntheticDrive(drive_move.root_folder_id, drive_move.blob)

        class SyntheticConnections:
            def resolve(self, requested_owner, target_id):
                assert requested_owner == owner_id
                assert target_id == drive_move.target_id
                return ResolvedDriveMoveTarget(
                    target_id=target_id,
                    category="Contas",
                    folder_label="Energia",
                    period_layout="YYYY/MM",
                    connection_id=drive_move.drive_connection_id,
                    root_folder_id=drive_move.root_folder_id,
                    drive_resource=synthetic_drive,
                )

        drive_worker = PostgresDriveMoveWorkerFactory(
            database, SyntheticConnections(), clock=lambda: now
        ).create(
            owner_id,
            worker_id="synthetic-drive-plan-worker",
            lease_seconds=10,
            heartbeat_seconds=3,
        )
        assert drive_worker.run_once()
        moved_file = synthetic_drive.files_resource.items[drive_move.blob.file_id]
        assert moved_file["parents"] != [drive_move.root_folder_id]
        assert len(synthetic_drive.files_resource.created_folders) == 4
        assert len(synthetic_drive.files_resource.updates) == 1
        assert store.get(drive_job.id).status == "succeeded"

        conflicting_command = replace(
            drive_move,
            plan_id=str(uuid4()),
            plan_item_id=str(uuid4()),
            approval_id=str(uuid4()),
            target_path=("Contas", "Energia", "2026", "10"),
        )
        conflicting_plan = replace(
            plan_item,
            plan_id=conflicting_command.plan_id,
            plan_item_id=conflicting_command.plan_item_id,
            target_path=conflicting_command.target_path,
        )
        plans.create(conflicting_plan, now=now)
        conflicting_job, _ = store.enqueue(
            "execute_plan",
            {"synthetic_conflict": True},
            conflicting_command.idempotency_key,
            now=now,
        )
        ids.append(conflicting_job.id)
        with pytest.raises(JobIdempotencyConflict):
            approvals.approve_and_enqueue(conflicting_command, now=now)
        with database.owner_transaction(owner_id) as connection:
            assert not connection.execute(
                """SELECT EXISTS (
                       SELECT 1 FROM docstore.drive_move_approvals
                       WHERE owner_id=%s AND id=%s
                   )""",
                (owner_id, conflicting_command.approval_id),
            ).fetchone()[0]
    finally:
        cleanup()
