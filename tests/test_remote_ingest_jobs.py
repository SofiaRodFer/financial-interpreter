from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from uuid import uuid4

import pytest

from financial_interpreter.infrastructure.job_store import Job
from financial_interpreter.infrastructure.oci_object_storage import OciStagedBlob
from financial_interpreter.infrastructure.postgres.document_intakes import (
    DocumentIntakeReceipt,
)
from financial_interpreter.infrastructure.worker import PermanentJobError
from financial_interpreter.modules.documents.remote_ingest_jobs import (
    RemoteDocumentIngestJobHandler,
)

_NOW = datetime(2026, 10, 8, 12, tzinfo=UTC)
_CONTENT = b"%PDF-1.4 synthetic document"


class _Context:
    def __init__(self) -> None:
        self.assertions = 0

    def assert_lease(self) -> None:
        self.assertions += 1


class _Receipts:
    def __init__(self, receipt: DocumentIntakeReceipt) -> None:
        self.receipt = receipt
        self.attention_codes: list[str] = []
        self.fail_complete_once = False

    def get(self, intake_id):
        return self.receipt if self.receipt.id == str(intake_id) else None

    def mark_completed(self, intake_id, document_id):
        if self.fail_complete_once:
            self.fail_complete_once = False
            raise RuntimeError("synthetic crash before receipt commit")
        self.receipt = replace(
            self.receipt,
            status="completed",
            document_id=document_id,
            updated_at=_NOW,
        )
        return self.receipt

    def mark_needs_attention(self, intake_id):
        self.attention_codes.append(str(intake_id))
        self.receipt = replace(self.receipt, status="needs_attention", updated_at=_NOW)
        return self.receipt


class _Staging:
    def __init__(self, receipt: DocumentIntakeReceipt) -> None:
        self.blob = OciStagedBlob(
            sha256=receipt.sha256,
            size_bytes=receipt.size_bytes,
            detected_mime=receipt.detected_mime,
            storage_key=receipt.storage_key,
            created=False,
        )
        self.content = _CONTENT
        self.deleted: list[str] = []

    def recover_for_intake(self, *, intake_id):
        return self.blob

    def open_verified(self, storage_key, expected_sha256, expected_size):
        assert storage_key == self.blob.storage_key
        assert expected_sha256 == self.blob.sha256
        assert expected_size == self.blob.size_bytes
        return BytesIO(self.content)

    def delete_verified(self, storage_key, expected_sha256, expected_size):
        self.deleted.append(storage_key)
        return True


class _Documents:
    def __init__(self) -> None:
        self.by_source_key: dict[str, str] = {}
        self.calls = 0

    def receive(self, source, original_name, *, source_kind, external_key):
        self.calls += 1
        content = source.read()
        assert content == _CONTENT
        assert original_name == "conta.pdf"
        assert source_kind == "telegram"
        return {"id": self.by_source_key.setdefault(external_key, "document-001")}


def _receipt(intake_id=None) -> DocumentIntakeReceipt:
    intake_id = intake_id or uuid4()
    digest = hashlib.sha256(_CONTENT).hexdigest()
    return DocumentIntakeReceipt(
        id=str(intake_id),
        source_kind="telegram",
        idempotency_key="telegram:update-001",
        original_name="conta.pdf",
        status="queued",
        storage_key=f"oci-stage:document-staging/{intake_id}.bin",
        sha256=digest,
        size_bytes=len(_CONTENT),
        detected_mime="application/pdf",
        document_id=None,
        job_id="job-001",
        created_at=_NOW,
        updated_at=_NOW,
    )


def _job(receipt: DocumentIntakeReceipt) -> Job:
    return Job(
        id="job-001",
        kind="ingest_remote",
        payload={"intake_id": receipt.id},
        idempotency_key=f"document-intake:{receipt.id}",
        status="running",
        attempts=1,
        retry_cycle=0,
        next_run_at=_NOW,
        lease_owner="worker-001",
        lease_until=_NOW,
        created_at=_NOW,
        last_error=None,
    )


def test_remote_intake_completes_and_removes_only_its_verified_staging_object():
    receipt = _receipt()
    receipts = _Receipts(receipt)
    staging = _Staging(receipt)
    documents = _Documents()
    context = _Context()

    RemoteDocumentIngestJobHandler(receipts, staging, documents)(_job(receipt), context)

    assert receipts.receipt.status == "completed"
    assert receipts.receipt.document_id == "document-001"
    assert staging.deleted == [receipt.storage_key]
    assert documents.calls == 1
    assert context.assertions >= 3


def test_retry_after_document_commit_reuses_the_same_source_and_cleans_up():
    receipt = _receipt()
    receipts = _Receipts(receipt)
    receipts.fail_complete_once = True
    staging = _Staging(receipt)
    documents = _Documents()
    handler = RemoteDocumentIngestJobHandler(receipts, staging, documents)

    with pytest.raises(RuntimeError, match="synthetic crash"):
        handler(_job(receipt), _Context())
    assert staging.deleted == []

    handler(_job(receipt), _Context())

    assert receipts.receipt.status == "completed"
    assert documents.calls == 2
    assert len(documents.by_source_key) == 1
    assert staging.deleted == [receipt.storage_key]


def test_missing_or_mismatched_staging_bytes_require_human_attention():
    receipt = _receipt()
    receipts = _Receipts(receipt)
    staging = _Staging(receipt)
    staging.blob = replace(staging.blob, sha256="f" * 64)
    handler = RemoteDocumentIngestJobHandler(receipts, staging, _Documents())

    with pytest.raises(PermanentJobError, match="staging_metadata_mismatch"):
        handler(_job(receipt), _Context())

    assert receipts.receipt.status == "needs_attention"
    assert receipts.attention_codes == [receipt.id]


def test_reprocessing_completed_receipt_only_retries_staging_cleanup():
    receipt = replace(_receipt(), status="completed", document_id="document-001")
    receipts = _Receipts(receipt)
    staging = _Staging(receipt)
    documents = _Documents()

    RemoteDocumentIngestJobHandler(receipts, staging, documents)(
        _job(receipt), _Context()
    )

    assert documents.calls == 0
    assert staging.deleted == [receipt.storage_key]


def test_handler_rejects_job_payload_not_bound_to_its_idempotency_key():
    receipt = _receipt()
    job = replace(_job(receipt), idempotency_key="document-intake:another-id")
    handler = RemoteDocumentIngestJobHandler(
        _Receipts(receipt), _Staging(receipt), _Documents()
    )

    with pytest.raises(PermanentJobError, match="idempotency_mismatch"):
        handler(job, _Context())
