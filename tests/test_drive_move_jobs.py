from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID, uuid4

import pytest

from financial_interpreter.connectors.google_drive_blob_store import (
    _BLOB_HASH_PROPERTY,
    DriveStoredBlob,
)
from financial_interpreter.connectors.google_drive_folder_organizer import (
    GoogleDriveFolderOrganizer,
)
from financial_interpreter.infrastructure.database import DocumentsDatabase
from financial_interpreter.infrastructure.job_store import JobStore
from financial_interpreter.infrastructure.worker import (
    JobLeaseLost,
    PermanentJobError,
    PersistedJobWorker,
)
from financial_interpreter.modules.documents.drive_move_jobs import (
    ApprovedDriveMove,
    DriveMoveJobHandler,
)
from financial_interpreter.modules.documents.drive_move_plans import DriveMovePlanItem
from financial_interpreter.modules.documents.drive_move_service import (
    ResolvedDriveMoveTarget,
)

_OWNER = UUID("b5a77131-e056-477c-bc08-37b4ca810f48")
_CONNECTION = "drive-test-connection"
_ROOT = "synthetic-test-root"
_FILE_ID = "synthetic-file-001"
_HASH = "a" * 64
_NOW = datetime(2026, 10, 8, 12, tzinfo=UTC)


class _Request:
    def __init__(self, response: Any) -> None:
        self.response = response

    def execute(self) -> Any:
        return dict(self.response) if isinstance(self.response, dict) else self.response


class _Files:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {
            _ROOT: {
                "id": _ROOT,
                "name": "Synthetic root",
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [],
                "capabilities": {"canAddChildren": True},
                "trashed": False,
            },
            _FILE_ID: {
                "id": _FILE_ID,
                "name": "document-test.pdf",
                "mimeType": "application/pdf",
                "parents": [_ROOT],
                "size": "17",
                "appProperties": {_BLOB_HASH_PROPERTY: _HASH},
                "capabilities": {"canDownload": True, "canMoveItemWithinDrive": True},
                "trashed": False,
            },
        }
        self.create_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []
        self.next_id = 0

    def get(self, **kwargs: Any) -> _Request:
        return _Request(self.items[kwargs["fileId"]])

    def list(self, **kwargs: Any) -> _Request:
        parent = re.search(r"'([^']+)' in parents", kwargs["q"])
        name = re.search(r"name = '((?:\\'|[^'])*)'", kwargs["q"])
        parent_id = parent.group(1) if parent else None
        requested_name = name.group(1).replace("\\'", "'") if name else None
        files = [
            item
            for item in self.items.values()
            if item.get("parents") == [parent_id]
            and item.get("name") == requested_name
            and item.get("mimeType") == "application/vnd.google-apps.folder"
            and item.get("trashed") is not True
        ]
        return _Request({"files": files})

    def create(self, **kwargs: Any) -> _Request:
        self.create_calls.append(kwargs)
        self.next_id += 1
        body = kwargs["body"]
        item = {
            "id": f"synthetic-folder-{self.next_id}",
            **body,
            "capabilities": {"canAddChildren": True},
            "trashed": False,
        }
        self.items[item["id"]] = item
        return _Request(item)

    def update(self, **kwargs: Any) -> _Request:
        self.update_calls.append(kwargs)
        item = self.items[kwargs["fileId"]]
        if kwargs.get("addParents"):
            item["parents"] = [kwargs["addParents"]]
        if kwargs.get("body"):
            item.update(kwargs["body"])
        return _Request(item)


class _Drive:
    def __init__(self) -> None:
        self.files_resource = _Files()

    def files(self) -> _Files:
        return self.files_resource


class _Context:
    def __init__(self) -> None:
        self.assertions = 0

    def assert_lease(self) -> None:
        self.assertions += 1


class _LeaseLostBeforeFirstWrite(_Context):
    def assert_lease(self) -> None:
        self.assertions += 1
        if self.assertions == 2:
            raise JobLeaseLost("synthetic lease expired")


def _command(
    *,
    owner_id: UUID = _OWNER,
    document_id: str = "document-synthetic-001",
    approved_at: datetime = _NOW - timedelta(hours=1),
    expires_at: datetime = _NOW + timedelta(hours=1),
) -> ApprovedDriveMove:
    return ApprovedDriveMove(
        plan_id=str(uuid4()),
        plan_item_id=str(uuid4()),
        approval_id=str(uuid4()),
        approved_by=str(owner_id),
        approved_at=approved_at,
        approval_expires_at=expires_at,
        document_id=document_id,
        document_revision=3,
        target_id="synthetic-account-001",
        drive_connection_id=_CONNECTION,
        root_folder_id=_ROOT,
        expected_source_folder_id=_ROOT,
        target_path=("Contas", "Energia", "2026", "09"),
        blob=DriveStoredBlob(
            sha256=_HASH,
            size_bytes=17,
            detected_mime="application/pdf",
            storage_key=f"gdrive:{_FILE_ID}",
            file_id=_FILE_ID,
            name="document-test.pdf",
            created=False,
        ),
    )


def _store(directory: str) -> JobStore:
    database = DocumentsDatabase(Path(directory) / "documents.sqlite3")
    database.apply_migrations()
    return JobStore(database)


def _handler(
    drive: _Drive,
    *,
    root: str = _ROOT,
    started_approvals: set[str] | None = None,
) -> DriveMoveJobHandler:
    started = started_approvals if started_approvals is not None else set()

    def approval_is_current(owner: UUID, command: ApprovedDriveMove) -> bool:
        return _NOW < command.approval_expires_at or command.approval_id in started

    def authorize_write(owner: UUID, command: ApprovedDriveMove) -> bool:
        if _NOW < command.approval_expires_at:
            started.add(command.approval_id)
            return True
        return command.approval_id in started

    return DriveMoveJobHandler(
        owner_id=_OWNER,
        target_for_owner=lambda owner, target_id: ResolvedDriveMoveTarget(
            target_id=target_id,
            category="Contas",
            folder_label="Energia",
            period_layout="YYYY/MM",
            connection_id=_CONNECTION,
            root_folder_id=root,
            drive_resource=drive,
        ),
        approval_is_current=approval_is_current,
        authorize_write=authorize_write,
        clock=lambda: _NOW,
    )


def _enqueue(
    store: JobStore,
    command: ApprovedDriveMove,
    *,
    now: datetime = _NOW,
):
    return store.enqueue(
        "execute_plan",
        command.to_payload(),
        command.idempotency_key,
        now=now,
    )


def test_move_snapshot_is_persisted_as_an_idempotent_job_without_credentials():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        command = _command()

        first, inserted = _enqueue(store, command)
        repeated, repeated_inserted = _enqueue(store, command)

        assert first.kind == "execute_plan"
        assert first.status == "queued"
        assert first.id == repeated.id
        assert inserted is True
        assert repeated_inserted is False
        payload_text = json.dumps(first.payload).casefold()
        assert "token" not in payload_text
        assert "secret" not in payload_text
        assert first.payload["plan_hash"] == command.plan_hash


def test_drive_move_plan_round_trip_is_immutable_and_owner_approved():
    command = _command()
    plan = DriveMovePlanItem(
        plan_id=command.plan_id,
        plan_item_id=command.plan_item_id,
        created_by=str(_OWNER),
        created_at=command.approved_at,
        expires_at=command.approval_expires_at,
        document_id=command.document_id,
        document_revision=command.document_revision,
        target_id=command.target_id,
        drive_connection_id=command.drive_connection_id,
        root_folder_id=command.root_folder_id,
        expected_source_folder_id=command.expected_source_folder_id,
        target_path=command.target_path,
        blob=command.blob,
    )

    restored = DriveMovePlanItem.from_record(plan.to_record())
    assert restored == plan
    assert restored.matches_approved_move(command)

    changed = plan.to_record()
    changed["target_path"] = ["Contas", "Outra", "2026", "09"]
    with pytest.raises(ValueError, match="hash"):
        DriveMovePlanItem.from_record(changed)

    with pytest.raises(PermissionError, match="principal dono"):
        plan.approve(
            approval_id=str(uuid4()),
            approved_by=str(uuid4()),
            approved_at=_NOW,
            approval_expires_at=_NOW + timedelta(hours=1),
        )

    approved = plan.approve(
        approval_id=str(uuid4()),
        approved_by=str(_OWNER),
        approved_at=_NOW,
        approval_expires_at=_NOW + timedelta(hours=1),
    )
    assert approved.plan_id == plan.plan_id
    assert approved.plan_item_id == plan.plan_item_id
    assert restored.matches_approved_move(approved)


def test_persisted_worker_moves_same_file_and_replays_as_reconciliation():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        command = _command()
        job, inserted = _enqueue(store, command)
        assert inserted

        claimed = store.claim("test-worker", now=_NOW)
        assert claimed is not None and claimed.id == job.id
        context = _Context()
        handler = _handler(drive)

        handler(claimed, context)  # type: ignore[arg-type]
        handler(claimed, context)  # same operation after a lost completion response

        organizer = GoogleDriveFolderOrganizer(drive, _ROOT)
        destination = organizer.find_path(command.target_path)
        assert destination is not None
        assert drive.files_resource.items[_FILE_ID]["parents"] == [
            destination.folder_id
        ]
        assert len(drive.files_resource.update_calls) == 1
        assert context.assertions >= 3


def test_worker_runs_durable_job_against_drive_adapter_and_records_success():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        job, _ = _enqueue(store, _command())
        worker = PersistedJobWorker(
            store,
            {"execute_plan": _handler(drive)},
            worker_id="drive-test-worker",
            lease_seconds=5,
            heartbeat_seconds=1,
            idle_seconds=0.01,
            clock=lambda: _NOW,
        )

        assert worker.run_once()

        completed = store.get(job.id)
        assert completed is not None
        assert completed.status == "succeeded"
        assert drive.files_resource.items[_FILE_ID]["parents"] != [_ROOT]


def test_changed_source_conflicts_before_creating_any_target_folder():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        other = {
            "id": "other-source",
            "name": "Other source",
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [_ROOT],
            "capabilities": {"canAddChildren": True},
            "trashed": False,
        }
        drive.files_resource.items["other-source"] = other
        drive.files_resource.items[_FILE_ID]["parents"] = ["other-source"]
        job, _ = _enqueue(store, _command())
        claimed = store.claim("test-worker", now=_NOW)
        assert claimed is not None and claimed.id == job.id

        with pytest.raises(PermanentJobError, match="source_changed"):
            _handler(drive)(claimed, _Context())  # type: ignore[arg-type]

        assert drive.files_resource.create_calls == []
        assert drive.files_resource.update_calls == []


def test_expired_first_attempt_fails_before_any_drive_write():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        command = _command(
            approved_at=_NOW - timedelta(hours=2),
            expires_at=_NOW - timedelta(minutes=1),
        )
        queued_at = _NOW - timedelta(minutes=2)
        job, _ = _enqueue(store, command, now=queued_at)
        claimed = store.claim("first-worker", now=_NOW)
        assert claimed is not None and claimed.id == job.id

        with pytest.raises(PermanentJobError, match="approval_missing_or_stale"):
            _handler(drive)(claimed, _Context())  # type: ignore[arg-type]

        assert drive.files_resource.create_calls == []
        assert drive.files_resource.update_calls == []


def test_expired_retry_can_finish_the_same_item_after_it_started():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        command = _command(
            approved_at=_NOW - timedelta(hours=2),
            expires_at=_NOW - timedelta(minutes=1),
        )
        queued_at = _NOW - timedelta(minutes=2)
        job, _ = _enqueue(store, command, now=queued_at)
        claimed = store.claim("first-worker", now=queued_at)
        assert claimed is not None and claimed.id == job.id
        store.fail(
            claimed,
            "transient_drive_timeout",
            retryable=True,
            retry_after_seconds=1,
            now=queued_at + timedelta(seconds=1),
        )
        # The first attempt created the target folders, then lost its response
        # before moving the file. The retry is still the same approved item.
        GoogleDriveFolderOrganizer(drive, _ROOT).ensure_path(command.target_path)
        worker = PersistedJobWorker(
            store,
            {"execute_plan": _handler(drive, started_approvals={command.approval_id})},
            worker_id="retry-worker",
            lease_seconds=5,
            heartbeat_seconds=1,
            idle_seconds=0.01,
            clock=lambda: _NOW,
        )

        assert worker.run_once()

        completed = store.get(job.id)
        assert completed is not None and completed.status == "succeeded"
        assert len(drive.files_resource.update_calls) == 1


def test_worker_does_not_write_after_losing_lease_before_folder_creation():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        command = _command()
        job, _ = _enqueue(store, command)
        claimed = store.claim("test-worker", now=_NOW)
        assert claimed is not None and claimed.id == job.id

        with pytest.raises(JobLeaseLost):
            _handler(drive)(claimed, _LeaseLostBeforeFirstWrite())  # type: ignore[arg-type]

        assert drive.files_resource.create_calls == []
        assert drive.files_resource.update_calls == []


def test_worker_refuses_job_without_matching_persisted_approval():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        job, _ = _enqueue(store, _command())
        claimed = store.claim("test-worker", now=_NOW)
        assert claimed is not None and claimed.id == job.id
        handler = DriveMoveJobHandler(
            owner_id=_OWNER,
            target_for_owner=lambda owner, target_id: ResolvedDriveMoveTarget(
                target_id=target_id,
                category="Contas",
                folder_label="Energia",
                period_layout="YYYY/MM",
                connection_id=_CONNECTION,
                root_folder_id=_ROOT,
                drive_resource=drive,
            ),
            approval_is_current=lambda owner, command: False,
            authorize_write=lambda owner, command: False,
            clock=lambda: _NOW,
        )

        with pytest.raises(PermanentJobError, match="approval_missing_or_stale"):
            handler(claimed, _Context())  # type: ignore[arg-type]

        assert drive.files_resource.create_calls == []
        assert drive.files_resource.update_calls == []


def test_worker_refuses_changed_logical_target_before_drive_access():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        job, _ = _enqueue(store, _command())
        claimed = store.claim("test-worker", now=_NOW)
        assert claimed is not None and claimed.id == job.id
        handler = DriveMoveJobHandler(
            owner_id=_OWNER,
            target_for_owner=lambda owner, target_id: ResolvedDriveMoveTarget(
                target_id=target_id,
                category="Contas",
                folder_label="Energia - antiga",
                period_layout="YYYY/MM",
                connection_id=_CONNECTION,
                root_folder_id=_ROOT,
                drive_resource=drive,
            ),
            approval_is_current=lambda owner, command: True,
            authorize_write=lambda owner, command: True,
            clock=lambda: _NOW,
        )

        with pytest.raises(PermanentJobError, match="target_changed"):
            handler(claimed, _Context())  # type: ignore[arg-type]

        assert drive.files_resource.create_calls == []
        assert drive.files_resource.update_calls == []


def test_job_payload_hash_detects_changes_before_any_drive_access():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        job, _ = _enqueue(store, _command())
        modified = dict(job.payload)
        modified["document_revision"] = 4
        bad_job = replace(job, payload=modified)

        with pytest.raises(PermanentJobError, match="invalid_drive_move_plan"):
            _handler(drive)(bad_job, _Context())  # type: ignore[arg-type]

        assert drive.files_resource.create_calls == []
        assert drive.files_resource.update_calls == []


def test_job_rejects_malformed_target_path_before_any_drive_access():
    with TemporaryDirectory() as directory:
        store = _store(directory)
        drive = _Drive()
        job, _ = _enqueue(store, _command())
        malformed_payload = dict(job.payload)
        malformed_payload["target_path"] = ["Contas", "Energia"]
        malformed_job = replace(job, payload=malformed_payload)

        with pytest.raises(PermanentJobError, match="invalid_drive_move_plan"):
            _handler(drive)(malformed_job, _Context())  # type: ignore[arg-type]

        assert drive.files_resource.create_calls == []
        assert drive.files_resource.update_calls == []
