"""Casos de uso documentais e revisão humana de classificação."""

from __future__ import annotations

import shutil
import tempfile
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from ...connectors.extraction.local_documents import (
    EXTRACTOR_VERSION,
    ExtractionResult,
    extract_local_document,
)
from ...infrastructure.file_store import (
    BlobIntegrityError,
    DocumentBlobStorePort,
)
from .classification_service import (
    DOCUMENT_CATEGORIES,
    DOCUMENT_TYPES,
    DocumentClassificationService,
)
from .errors import DocumentNotFound
from .groups import DocumentGroupService
from .repository_port import DocumentRepositoryPort, DocumentSourceKind


class DocumentFileUnavailable(RuntimeError):
    """O registro do documento existe, mas os bytes não estão íntegros/disponíveis."""


class DocumentService:
    def __init__(
        self,
        repository: DocumentRepositoryPort,
        blobs: DocumentBlobStorePort,
        *,
        extractor: Callable[[Path, str], ExtractionResult] | None = None,
    ) -> None:
        self.repository = repository
        self.blobs = blobs
        self.extractor = extractor or extract_local_document
        self.classification_service = DocumentClassificationService(repository)
        self.group_service = DocumentGroupService(repository)

    def is_ready(self) -> bool:
        return self.repository.is_ready()

    def is_grouping_ready(self) -> bool:
        return self.group_service.is_grouping_ready()

    def create_bill_payment_group(
        self,
        primary_document_id: str,
        related_document_id: str,
        *,
        expected_primary_revision: int,
        expected_related_revision: int,
    ) -> dict[str, object]:
        return self.group_service.create_bill_payment_group(
            primary_document_id,
            related_document_id,
            expected_primary_revision=expected_primary_revision,
            expected_related_revision=expected_related_revision,
        )

    def add_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_anchor_revision: int,
        expected_related_revision: int,
        expected_group_revision: int,
    ) -> dict[str, object]:
        return self.group_service.add_bill_payment_member(
            anchor_document_id,
            group_id,
            related_document_id,
            expected_anchor_revision=expected_anchor_revision,
            expected_related_revision=expected_related_revision,
            expected_group_revision=expected_group_revision,
        )

    def remove_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_group_revision: int,
    ) -> dict[str, object]:
        return self.group_service.remove_bill_payment_member(
            anchor_document_id,
            group_id,
            related_document_id,
            expected_group_revision=expected_group_revision,
        )

    def list_documents(
        self, *, limit: int = 50, offset: int = 0
    ) -> list[dict[str, object]]:
        return self.repository.list(limit=limit, offset=offset)

    def summary(self) -> dict[str, int]:
        return self.repository.summary()

    def get_document(self, document_id: str) -> dict[str, object] | None:
        item = self.repository.get(document_id)
        if item is not None:
            item.pop("storage_key", None)
        return item

    def receive(
        self,
        source: BinaryIO,
        original_name: str | None,
        *,
        source_kind: DocumentSourceKind = "local_upload",
        external_key: str | None = None,
    ) -> dict[str, object]:
        safe_source_kind, safe_external_key = _source_identity(
            source_kind, external_key
        )
        blob = self.blobs.put(source)
        safe_name = _safe_filename(original_name, blob.detected_mime)
        verified_stream = self.blobs.open_verified(
            blob.storage_key, blob.sha256, blob.size_bytes
        )
        with _materialize_stream(verified_stream, blob.detected_mime) as source_path:
            extraction = self.extractor(source_path, blob.detected_mime)
        item = self.repository.record_upload(
            blob,
            safe_name,
            extraction,
            source_kind=safe_source_kind,
            external_key=safe_external_key,
        )
        item.pop("storage_key", None)
        return item

    def revise_classification(
        self,
        document_id: str,
        *,
        expected_revision: int,
        document_type: str,
        category: str,
        target_name: str,
        period: str,
        amount: str,
        target_id: str = "",
        rule_suggestion: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return self.classification_service.revise_classification(
            document_id,
            expected_revision=expected_revision,
            document_type=document_type,
            category=category,
            target_name=target_name,
            target_id=target_id,
            period=period,
            amount=amount,
            rule_suggestion=rule_suggestion,
        )

    def content(self, document_id: str) -> tuple[BinaryIO, str, str, int]:
        item = self.repository.get(document_id)
        if item is None:
            raise DocumentNotFound(document_id)
        storage_key = str(item["storage_key"])
        digest = str(item["sha256"])
        size = int(item["size_bytes"])
        try:
            source = self.blobs.open_verified(storage_key, digest, size)
        except BlobIntegrityError as error:
            raise DocumentFileUnavailable(
                "O arquivo não pode ser aberto ou não passou pela verificação de integridade"
            ) from error
        return source, str(item["mime_type"]), str(item["name"]), size

    def extract_source_text(self, document_id: str) -> dict[str, str]:
        """Releitura local sob demanda; texto bruto nunca é persistido no SQLite."""
        source, mime_type, _, _ = self.content(document_id)
        with _materialize_stream(source, mime_type) as source_path:
            extraction = self.extractor(source_path, mime_type)
        if not extraction.source_text.strip():
            raise ValueError(
                "Este arquivo não tem texto local suficiente para um perfil por rótulo"
            )
        item = self.repository.get(document_id)
        if item is None:
            raise DocumentNotFound(document_id)
        return {
            "text": extraction.source_text,
            "extractor_id": "local_document_reader",
            "extractor_version": EXTRACTOR_VERSION,
            "sha256": str(item["sha256"]),
        }


def _safe_filename(value: str | None, mime_type: str) -> str:
    name = (value or "").replace("\\", "/").split("/")[-1]
    name = unicodedata.normalize("NFC", name)
    name = "".join(
        char for char in name if unicodedata.category(char) not in {"Cc", "Cf"}
    )
    name = " ".join(name.split()).strip(" .")[:180]
    if name:
        return name
    suffix = {
        "application/pdf": ".pdf",
        "application/xml": ".xml",
        "image/png": ".png",
        "image/jpeg": ".jpg",
    }.get(mime_type, ".bin")
    return f"documento{suffix}"


def _source_identity(
    source_kind: DocumentSourceKind, external_key: str | None
) -> tuple[DocumentSourceKind, str | None]:
    allowed = {"local_upload", "telegram", "whatsapp"}
    if not isinstance(source_kind, str) or source_kind not in allowed:
        raise ValueError("source_kind documental não permitido")
    if external_key is None:
        if source_kind != "local_upload":
            raise ValueError("external_key é obrigatório para origem remota")
        return source_kind, None
    if (
        not isinstance(external_key, str)
        or not external_key
        or len(external_key) > 240
        or any(
            not (char.isascii() and (char.isalnum() or char in "._:-"))
            for char in external_key
        )
    ):
        raise ValueError("external_key precisa ter até 240 caracteres seguros")
    return source_kind, external_key


@contextmanager
def _materialize_stream(source: BinaryIO, mime_type: str) -> Iterator[Path]:
    """Materializa bytes verificados só enquanto os extratores locais precisam de Path."""
    suffix = {
        "application/pdf": ".pdf",
        "application/xml": ".xml",
        "image/png": ".png",
        "image/jpeg": ".jpg",
    }.get(mime_type, ".bin")
    try:
        with tempfile.TemporaryDirectory(
            prefix="financial-interpreter-document-"
        ) as directory:
            path = Path(directory) / f"content{suffix}"
            with path.open("xb") as destination:
                shutil.copyfileobj(source, destination, length=64 * 1024)
                destination.flush()
            path.chmod(0o600)
            yield path
    finally:
        source.close()


__all__ = [
    "DOCUMENT_CATEGORIES",
    "DOCUMENT_TYPES",
    "DocumentFileUnavailable",
    "DocumentService",
]
