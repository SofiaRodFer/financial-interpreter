"""Application use case for durable document intake from any channel."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import BinaryIO, Literal, Protocol
from uuid import UUID

DocumentIntakeSource = Literal["local_upload", "telegram", "whatsapp"]


class IntakeReceipt(Protocol):
    id: str
    status: str
    original_name: str
    document_id: str | None
    job_id: str | None
    sha256: str | None
    size_bytes: int | None
    created_at: datetime
    updated_at: datetime


class IntakeReceiptRepository(Protocol):
    def reserve(
        self,
        source_kind: DocumentIntakeSource,
        idempotency_key: str,
        original_name: str,
    ) -> tuple[IntakeReceipt, bool]: ...

    def stage_and_enqueue(
        self, intake_id: str | UUID, blob: StagedIntakeBlob
    ) -> tuple[IntakeReceipt, bool]: ...

    def get(self, intake_id: str | UUID) -> IntakeReceipt | None: ...


class StagedIntakeBlob(Protocol):
    sha256: str
    size_bytes: int
    detected_mime: str
    storage_key: str


class IntakeStagingStore(Protocol):
    max_bytes: int

    def put_for_intake(
        self, source: BinaryIO, *, intake_id: str | UUID
    ) -> StagedIntakeBlob: ...


class DocumentIntakeError(RuntimeError):
    """The intake receipt is in a state that cannot accept another payload."""


class DocumentIntakeConflict(DocumentIntakeError):
    """An idempotency key was reused with conflicting intake metadata or bytes."""


class DocumentIntakeNotFound(DocumentIntakeError):
    """The receipt does not belong to this principal or does not exist."""


class DocumentIntakeTooLarge(DocumentIntakeError):
    """An intake payload exceeds the staging limit."""


class DocumentIntakeService:
    """Reserve, stage and enqueue an original without running OCR inline."""

    def __init__(
        self,
        receipts: IntakeReceiptRepository,
        staging: IntakeStagingStore,
    ) -> None:
        if staging.max_bytes < 1:
            raise ValueError("O limite de bytes do staging precisa ser positivo")
        self._receipts = receipts
        self._staging = staging
        self.max_bytes = staging.max_bytes

    def receive(
        self,
        source: BinaryIO,
        original_name: str,
        *,
        source_kind: DocumentIntakeSource,
        idempotency_key: str,
    ) -> dict[str, object]:
        receipt, receipt_created = self._receipts.reserve(
            source_kind, idempotency_key, original_name
        )
        if receipt.status in {"queued", "completed"}:
            digest, size_bytes = _fingerprint(source, self.max_bytes)
            if digest != receipt.sha256 or size_bytes != receipt.size_bytes:
                raise DocumentIntakeConflict(
                    "A chave de idempotência já foi usada com outro arquivo"
                )
            return _public_receipt(receipt, deduplicated=True)
        if receipt.status == "needs_attention":
            raise DocumentIntakeConflict("O arquivo exige revisão antes de novo envio")
        if receipt.status != "receiving":
            raise DocumentIntakeConflict("O estado da entrada documental é inválido")

        staged = self._staging.put_for_intake(source, intake_id=receipt.id)
        queued, job_created = self._receipts.stage_and_enqueue(receipt.id, staged)
        if queued.status not in {"queued", "completed"}:
            raise DocumentIntakeConflict("A entrada documental não foi enfileirada")
        return _public_receipt(
            queued,
            deduplicated=not receipt_created or not job_created,
        )

    def get(self, intake_id: str | UUID) -> dict[str, object]:
        try:
            normalized_id = UUID(str(intake_id))
        except (AttributeError, TypeError, ValueError):
            raise DocumentIntakeNotFound(
                "A entrada documental não foi encontrada"
            ) from None
        receipt = self._receipts.get(normalized_id)
        if receipt is None:
            raise DocumentIntakeNotFound("A entrada documental não foi encontrada")
        return _public_receipt(receipt, deduplicated=False)


def _public_receipt(receipt: IntakeReceipt, *, deduplicated: bool) -> dict[str, object]:
    return {
        "id": receipt.id,
        "status": receipt.status,
        "original_name": receipt.original_name,
        "document_id": receipt.document_id,
        "job_id": receipt.job_id,
        "created_at": receipt.created_at.isoformat(),
        "updated_at": receipt.updated_at.isoformat(),
        "deduplicated": deduplicated,
    }


def _fingerprint(source: BinaryIO, max_bytes: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    size_bytes = 0
    while chunk := source.read(64 * 1024):
        size_bytes += len(chunk)
        if size_bytes > max_bytes:
            raise DocumentIntakeTooLarge("O arquivo excede o limite permitido")
        digest.update(chunk)
    return digest.hexdigest(), size_bytes


__all__ = [
    "DocumentIntakeConflict",
    "DocumentIntakeError",
    "DocumentIntakeNotFound",
    "DocumentIntakeService",
    "DocumentIntakeSource",
    "DocumentIntakeTooLarge",
]
