"""Casos de uso do acervo local e da revisão humana de classificação."""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import BinaryIO

from ...connectors.extraction.local_documents import extract_local_document
from ...infrastructure.file_store import (
    BlobIntegrityError,
    DocumentBlobStore,
)
from .classification_service import (
    DOCUMENT_CATEGORIES,
    DOCUMENT_TYPES,
    DocumentClassificationService,
)
from .groups import DocumentGroupService
from .repository import DocumentNotFound, DocumentRepository


class DocumentFileUnavailable(RuntimeError):
    """O registro do documento existe, mas os bytes locais não estão íntegros."""


class DocumentService:
    def __init__(
        self, repository: DocumentRepository, blobs: DocumentBlobStore
    ) -> None:
        self.repository = repository
        self.blobs = blobs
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
    ) -> dict[str, object]:
        blob = self.blobs.put(source)
        safe_name = _safe_filename(original_name, blob.detected_mime)
        extraction = extract_local_document(blob.path, blob.detected_mime)
        item = self.repository.record_upload(blob, safe_name, extraction)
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

    def content(self, document_id: str) -> tuple[Path, str, str]:
        item = self.repository.get(document_id)
        if item is None:
            raise DocumentNotFound(document_id)
        storage_key = str(item["storage_key"])
        digest = str(item["sha256"])
        size = int(item["size_bytes"])
        if not self.blobs.verify(storage_key, digest, size):
            raise DocumentFileUnavailable(
                "Os bytes guardados não passaram pela verificação de integridade"
            )
        try:
            path = self.blobs.resolve_path(storage_key)
        except BlobIntegrityError as error:
            raise DocumentFileUnavailable(
                "O arquivo local não pode ser aberto"
            ) from error
        return path, str(item["mime_type"]), str(item["name"])

    def extract_source_text(self, document_id: str) -> dict[str, str]:
        """Releitura local sob demanda; texto bruto nunca é persistido no SQLite."""
        path, mime_type, _ = self.content(document_id)
        extraction = extract_local_document(path, mime_type)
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
            "extractor_version": "2",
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


__all__ = [
    "DOCUMENT_CATEGORIES",
    "DOCUMENT_TYPES",
    "DocumentFileUnavailable",
    "DocumentService",
]
