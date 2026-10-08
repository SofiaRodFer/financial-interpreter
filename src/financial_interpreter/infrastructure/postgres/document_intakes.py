"""Owner-scoped intake receipts and transactional document-ingest jobs."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from ...infrastructure.file_store import BlobReference
from .job_store import PostgresJobStore
from .session import PostgresDatabase

DocumentIntakeSource = Literal["local_upload", "telegram", "whatsapp"]
_SOURCE_KINDS = frozenset({"local_upload", "telegram", "whatsapp"})
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,240}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_STORAGE_KEY = re.compile(r"^oci-stage:[A-Za-z0-9._/-]{1,1024}$")
_MIME_TYPES = frozenset(
    {"application/pdf", "application/xml", "image/jpeg", "image/png"}
)
_FILENAME_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

_COLUMNS = """
    id, source_kind, idempotency_key, original_name, status, storage_key,
    sha256, size_bytes, detected_mime, document_id, job_id, created_at, updated_at
"""


class DocumentIntakeError(RuntimeError):
    """Invalid state or conflicting idempotent document intake."""


class DocumentIntakeConflict(DocumentIntakeError):
    """The same idempotency key was reused for a different intake payload."""


class DocumentIntakeNotFound(DocumentIntakeError):
    """The receipt does not belong to the authenticated owner or does not exist."""


@dataclass(frozen=True)
class DocumentIntakeReceipt:
    id: str
    source_kind: DocumentIntakeSource
    idempotency_key: str
    original_name: str
    status: Literal["receiving", "queued", "completed", "needs_attention"]
    storage_key: str | None
    sha256: str | None
    size_bytes: int | None
    detected_mime: str | None
    document_id: str | None
    job_id: str | None
    created_at: datetime
    updated_at: datetime


class PostgresDocumentIntakeStore:
    """Persist the request receipt and queue the worker in one owner transaction.

    The caller must reserve before writing the OCI staging object. The receipt
    UUID is the object's stable key, so a retry can reconcile an uncertain OCI
    write without listing the bucket. Staging metadata and its ``ingest_remote``
    job are then committed atomically in PostgreSQL.
    """

    def __init__(
        self,
        database: PostgresDatabase,
        owner_id: UUID | str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        try:
            self.owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id precisa ser um UUID válido") from None
        self.database = database
        self.jobs = PostgresJobStore(database, self.owner_id)
        self.clock = clock

    def reserve(
        self,
        source_kind: DocumentIntakeSource,
        idempotency_key: str,
        original_name: str,
    ) -> tuple[DocumentIntakeReceipt, bool]:
        source = _source_kind(source_kind)
        key = _idempotency_key(idempotency_key)
        name = _original_name(original_name)
        moment = _timestamp(self.clock())
        proposed_id = uuid4()

        with self.database.owner_transaction(self.owner_id) as connection:
            inserted = connection.execute(
                f"""INSERT INTO docstore.document_intake_receipts(
                       owner_id,id,source_kind,idempotency_key,original_name,status,
                       created_at,updated_at
                   ) VALUES (%s,%s,%s,%s,%s,'receiving',%s,%s)
                   ON CONFLICT (owner_id,source_kind,idempotency_key) DO NOTHING
                   RETURNING {_COLUMNS}""",
                (
                    self.owner_id,
                    proposed_id,
                    source,
                    key,
                    name,
                    moment,
                    moment,
                ),
            ).fetchone()
            if inserted is not None:
                return _receipt(inserted), True

            existing = connection.execute(
                f"""SELECT {_COLUMNS} FROM docstore.document_intake_receipts
                    WHERE owner_id=%s AND source_kind=%s AND idempotency_key=%s
                    FOR UPDATE""",
                (self.owner_id, source, key),
            ).fetchone()
            if existing is None:
                raise DocumentIntakeError("O recibo de ingestão não foi persistido")
            receipt = _receipt(existing)
            if receipt.original_name != name:
                raise DocumentIntakeConflict(
                    "A chave de idempotência já foi usada com outro nome de arquivo"
                )
            return receipt, False

    def stage_and_enqueue(
        self, intake_id: UUID | str, blob: BlobReference
    ) -> tuple[DocumentIntakeReceipt, bool]:
        receipt_id = _intake_id(intake_id)
        storage_key, digest, size_bytes, detected_mime = _blob_metadata(
            blob, receipt_id
        )
        moment = _timestamp(self.clock())

        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                f"""SELECT {_COLUMNS} FROM docstore.document_intake_receipts
                    WHERE owner_id=%s AND id=%s FOR UPDATE""",
                (self.owner_id, receipt_id),
            ).fetchone()
            if row is None:
                raise DocumentIntakeNotFound("O recibo de ingestão não foi encontrado")
            receipt = _receipt(row)

            if receipt.status != "receiving":
                if not _same_blob(
                    receipt, storage_key, digest, size_bytes, detected_mime
                ):
                    raise DocumentIntakeConflict(
                        "O recibo já foi associado a outro arquivo"
                    )
                return receipt, False

            job, job_created = self.jobs.enqueue_in_transaction(
                connection,
                "ingest_remote",
                {"intake_id": str(receipt_id)},
                f"document-intake:{receipt_id}",
                now=moment,
            )
            updated = connection.execute(
                f"""UPDATE docstore.document_intake_receipts
                    SET status='queued',storage_key=%s,sha256=%s,size_bytes=%s,
                        detected_mime=%s,job_id=%s,updated_at=%s
                    WHERE owner_id=%s AND id=%s
                    RETURNING {_COLUMNS}""",
                (
                    storage_key,
                    digest,
                    size_bytes,
                    detected_mime,
                    job.id,
                    moment,
                    self.owner_id,
                    receipt_id,
                ),
            ).fetchone()
            if updated is None:
                raise DocumentIntakeError(
                    "O recibo de ingestão mudou durante a gravação"
                )
            return _receipt(updated), job_created

    def mark_completed(
        self, intake_id: UUID | str, document_id: str
    ) -> DocumentIntakeReceipt:
        receipt_id = _intake_id(intake_id)
        safe_document_id = _document_id(document_id)
        moment = _timestamp(self.clock())

        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                f"""SELECT {_COLUMNS} FROM docstore.document_intake_receipts
                    WHERE owner_id=%s AND id=%s FOR UPDATE""",
                (self.owner_id, receipt_id),
            ).fetchone()
            if row is None:
                raise DocumentIntakeNotFound("O recibo de ingestão não foi encontrado")
            receipt = _receipt(row)
            if receipt.status == "completed":
                if receipt.document_id != safe_document_id:
                    raise DocumentIntakeConflict(
                        "O recibo já foi concluído com outro documento"
                    )
                return receipt
            if receipt.status not in {"queued", "needs_attention"}:
                raise DocumentIntakeConflict(
                    "O recibo ainda não tem um job de ingestão enfileirado"
                )
            updated = connection.execute(
                f"""UPDATE docstore.document_intake_receipts
                    SET status='completed',document_id=%s,updated_at=%s
                    WHERE owner_id=%s AND id=%s
                    RETURNING {_COLUMNS}""",
                (safe_document_id, moment, self.owner_id, receipt_id),
            ).fetchone()
            if updated is None:
                raise DocumentIntakeError(
                    "O recibo de ingestão mudou durante a gravação"
                )
            return _receipt(updated)

    def mark_needs_attention(self, intake_id: UUID | str) -> DocumentIntakeReceipt:
        receipt_id = _intake_id(intake_id)
        moment = _timestamp(self.clock())
        with self.database.owner_transaction(self.owner_id) as connection:
            updated = connection.execute(
                f"""UPDATE docstore.document_intake_receipts
                    SET status='needs_attention',updated_at=%s
                    WHERE owner_id=%s AND id=%s AND status='queued'
                    RETURNING {_COLUMNS}""",
                (moment, self.owner_id, receipt_id),
            ).fetchone()
            if updated is None:
                raise DocumentIntakeConflict(
                    "O recibo precisa estar enfileirado antes de exigir revisão"
                )
            return _receipt(updated)

    def get(self, intake_id: UUID | str) -> DocumentIntakeReceipt | None:
        receipt_id = _intake_id(intake_id)
        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                f"""SELECT {_COLUMNS} FROM docstore.document_intake_receipts
                    WHERE owner_id=%s AND id=%s""",
                (self.owner_id, receipt_id),
            ).fetchone()
        return _receipt(row) if row is not None else None


def _source_kind(value: str) -> DocumentIntakeSource:
    if not isinstance(value, str) or value not in _SOURCE_KINDS:
        raise ValueError("source_kind precisa ser local_upload, telegram ou whatsapp")
    return value  # type: ignore[return-value]


def _idempotency_key(value: str) -> str:
    if not isinstance(value, str) or not _IDEMPOTENCY_KEY.fullmatch(value):
        raise ValueError("idempotency_key deve ter 1 a 240 caracteres seguros")
    return value


def _original_name(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("original_name deve ser texto")
    name = value.strip()
    if (
        not name
        or len(name) > 255
        or "/" in name
        or "\\" in name
        or _FILENAME_CONTROL.search(name)
    ):
        raise ValueError("original_name inválido")
    return name


def _blob_metadata(blob: BlobReference, intake_id: UUID) -> tuple[str, str, int, str]:
    storage_key = getattr(blob, "storage_key", None)
    digest = getattr(blob, "sha256", None)
    size_bytes = getattr(blob, "size_bytes", None)
    detected_mime = getattr(blob, "detected_mime", None)
    if not isinstance(storage_key, str) or not _STORAGE_KEY.fullmatch(storage_key):
        raise ValueError("storage_key do staging OCI inválida")
    object_path = storage_key.removeprefix("oci-stage:")
    segments = object_path.split("/")
    if (
        len(segments) < 2
        or segments[-1] != f"{intake_id}.bin"
        or any(segment in {"", ".", ".."} for segment in segments)
    ):
        raise ValueError("storage_key não corresponde ao recibo de ingestão")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ValueError("sha256 do staging inválido")
    if (
        not isinstance(size_bytes, int)
        or isinstance(size_bytes, bool)
        or size_bytes <= 0
    ):
        raise ValueError("size_bytes do staging inválido")
    if size_bytes > 2**63 - 1:
        raise OverflowError("size_bytes do staging excede o limite PostgreSQL BIGINT")
    if not isinstance(detected_mime, str) or detected_mime not in _MIME_TYPES:
        raise ValueError("detected_mime do staging inválido")
    return storage_key, digest, size_bytes, detected_mime


def _same_blob(
    receipt: DocumentIntakeReceipt,
    storage_key: str,
    digest: str,
    size_bytes: int,
    detected_mime: str,
) -> bool:
    return (
        receipt.storage_key == storage_key
        and receipt.sha256 == digest
        and receipt.size_bytes == size_bytes
        and receipt.detected_mime == detected_mime
    )


def _intake_id(value: UUID | str) -> UUID:
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        raise ValueError("intake_id precisa ser um UUID válido") from None


def _document_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError("document_id inválido")
    if any(ord(char) < 32 for char in value):
        raise ValueError("document_id inválido")
    return value


def _timestamp(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("clock deve retornar datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _receipt(row: tuple[object, ...]) -> DocumentIntakeReceipt:
    sha256 = row[6]
    return DocumentIntakeReceipt(
        id=str(row[0]),
        source_kind=row[1],  # type: ignore[arg-type]
        idempotency_key=str(row[2]),
        original_name=str(row[3]),
        status=row[4],  # type: ignore[arg-type]
        storage_key=row[5],  # type: ignore[arg-type]
        sha256=sha256.strip() if isinstance(sha256, str) else None,
        size_bytes=int(row[7]) if row[7] is not None else None,
        detected_mime=row[8],  # type: ignore[arg-type]
        document_id=row[9],  # type: ignore[arg-type]
        job_id=row[10],  # type: ignore[arg-type]
        created_at=row[11],  # type: ignore[arg-type]
        updated_at=row[12],  # type: ignore[arg-type]
    )


__all__ = [
    "DocumentIntakeConflict",
    "DocumentIntakeError",
    "DocumentIntakeNotFound",
    "DocumentIntakeReceipt",
    "DocumentIntakeSource",
    "PostgresDocumentIntakeStore",
]
