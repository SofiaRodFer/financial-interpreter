"""Idempotent consumer for documents staged by remote intake adapters."""

from __future__ import annotations

from typing import BinaryIO, NoReturn, Protocol
from uuid import UUID

from ...infrastructure.file_store import BlobIntegrityError
from ...infrastructure.job_store import Job
from ...infrastructure.oci_object_storage import OciStagedBlob
from ...infrastructure.worker import JobExecutionContext, PermanentJobError
from .repository_port import DocumentSourceKind


class DocumentIntakeStorePort(Protocol):
    def get(self, intake_id: str | UUID) -> DocumentIntakeReceiptPort | None: ...

    def mark_completed(self, intake_id: str | UUID, document_id: str) -> object: ...

    def mark_needs_attention(self, intake_id: str | UUID) -> object: ...


class DocumentIntakeReceiptPort(Protocol):
    id: str
    source_kind: DocumentSourceKind
    original_name: str
    status: str
    storage_key: str | None
    sha256: str | None
    size_bytes: int | None
    detected_mime: str | None
    document_id: str | None


class DocumentStagingStorePort(Protocol):
    def recover_for_intake(self, *, intake_id: str | UUID) -> OciStagedBlob | None: ...

    def open_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> BinaryIO: ...

    def delete_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> bool: ...


class RemoteDocumentReceiver(Protocol):
    def receive(
        self,
        source: BinaryIO,
        original_name: str | None,
        *,
        source_kind: DocumentSourceKind,
        external_key: str,
    ) -> dict[str, object]: ...


class RemoteDocumentIngestJobHandler:
    """Persist one staged original in Drive and the owner's document ledger.

    Every external write is idempotent by the intake UUID and file digest. If
    the process stops after Drive/ledger persistence but before the receipt is
    marked complete, the retried handler resolves to the same document.
    """

    def __init__(
        self,
        receipts: DocumentIntakeStorePort,
        staging: DocumentStagingStorePort,
        documents: RemoteDocumentReceiver,
    ) -> None:
        self._receipts = receipts
        self._staging = staging
        self._documents = documents

    def __call__(self, job: Job, context: JobExecutionContext) -> None:
        intake_id = _job_intake_id(job)
        receipt = self._receipts.get(intake_id)
        if receipt is None:
            raise PermanentJobError("intake_receipt_missing")
        if receipt.id != str(intake_id):
            raise PermanentJobError("intake_receipt_identity_mismatch")

        if receipt.status == "completed":
            self._delete_staging(receipt, context)
            return
        if receipt.status == "needs_attention":
            raise PermanentJobError("intake_needs_attention")
        if receipt.status != "queued":
            raise PermanentJobError("intake_receipt_not_queued")

        storage_key = receipt.storage_key
        expected_sha256 = receipt.sha256
        expected_size = receipt.size_bytes
        detected_mime = receipt.detected_mime
        if (
            not isinstance(storage_key, str)
            or not isinstance(expected_sha256, str)
            or not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or not isinstance(detected_mime, str)
        ):
            self._needs_attention(intake_id, context, "intake_metadata_incomplete")

        try:
            staged = self._staging.recover_for_intake(intake_id=intake_id)
        except BlobIntegrityError:
            self._needs_attention(intake_id, context, "staging_integrity_failed")
        if staged is None:
            self._needs_attention(intake_id, context, "staging_object_missing")
        if (
            staged.storage_key != storage_key
            or staged.sha256 != expected_sha256
            or staged.size_bytes != expected_size
            or staged.detected_mime != detected_mime
        ):
            self._needs_attention(intake_id, context, "staging_metadata_mismatch")

        source_kind = receipt.source_kind
        original_name = receipt.original_name
        if not isinstance(source_kind, str) or source_kind not in {
            "local_upload",
            "telegram",
            "whatsapp",
        }:
            self._needs_attention(intake_id, context, "intake_source_invalid")
        if not isinstance(original_name, str) or not original_name:
            self._needs_attention(intake_id, context, "intake_filename_invalid")

        try:
            source = self._staging.open_verified(
                storage_key, expected_sha256, expected_size
            )
        except BlobIntegrityError:
            self._needs_attention(intake_id, context, "staging_integrity_failed")

        with source:
            context.assert_lease()
            document = self._documents.receive(
                source,
                original_name,
                source_kind=source_kind,
                external_key=f"document-intake:{intake_id}",
            )
        document_id = document.get("id")
        if not isinstance(document_id, str) or not document_id:
            raise PermanentJobError("document_receiver_returned_no_id")

        context.assert_lease()
        self._receipts.mark_completed(intake_id, document_id)
        self._delete_staging(receipt, context)

    def _delete_staging(
        self, receipt: DocumentIntakeReceiptPort, context: JobExecutionContext
    ) -> None:
        storage_key = receipt.storage_key
        digest = receipt.sha256
        size_bytes = receipt.size_bytes
        if (
            not isinstance(storage_key, str)
            or not isinstance(digest, str)
            or not isinstance(size_bytes, int)
            or isinstance(size_bytes, bool)
        ):
            raise PermanentJobError("completed_intake_metadata_incomplete")
        context.assert_lease()
        self._staging.delete_verified(storage_key, digest, size_bytes)

    def _needs_attention(
        self,
        intake_id: UUID,
        context: JobExecutionContext,
        error_code: str,
    ) -> NoReturn:
        context.assert_lease()
        self._receipts.mark_needs_attention(intake_id)
        raise PermanentJobError(error_code)


def _job_intake_id(job: Job) -> UUID:
    if job.kind != "ingest_remote":
        raise PermanentJobError("unexpected_job_kind")
    value = job.payload.get("intake_id")
    if not isinstance(value, str) or len(job.payload) != 1:
        raise PermanentJobError("invalid_intake_job_payload")
    try:
        intake_id = UUID(value)
    except (AttributeError, TypeError, ValueError):
        raise PermanentJobError("invalid_intake_job_payload") from None
    if job.idempotency_key != f"document-intake:{intake_id}":
        raise PermanentJobError("intake_job_idempotency_mismatch")
    return intake_id


__all__ = [
    "DocumentIntakeReceiptPort",
    "DocumentIntakeStorePort",
    "DocumentStagingStorePort",
    "RemoteDocumentIngestJobHandler",
    "RemoteDocumentReceiver",
]
