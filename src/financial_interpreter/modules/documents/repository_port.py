"""Composite persistence contract used by the document application service."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from ...connectors.extraction.local_documents import ExtractionResult
from ...infrastructure.file_store import BlobReference
from .classification_service import DocumentClassificationRepository
from .groups import DocumentGroupRepository


@runtime_checkable
class DocumentRepositoryPort(
    DocumentClassificationRepository, DocumentGroupRepository, Protocol
):
    """Operations shared by the SQLite and hosted document repositories."""

    def list(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]: ...

    def summary(self) -> dict[str, int]: ...

    def get(self, document_id: str) -> dict[str, Any] | None: ...

    def record_upload(
        self,
        blob: BlobReference,
        original_name: str,
        extraction: ExtractionResult,
    ) -> dict[str, Any]: ...


__all__ = ["DocumentRepositoryPort"]
