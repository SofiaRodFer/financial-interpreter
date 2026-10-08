"""Shared read use case for request-scoped document metadata."""

from __future__ import annotations

from typing import Any, Protocol

from .errors import DocumentNotFound


class DocumentReadRepository(Protocol):
    def is_ready(self) -> bool: ...

    def is_grouping_ready(self) -> bool: ...

    def list(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]: ...

    def summary(self) -> dict[str, int]: ...

    def get(self, document_id: str) -> dict[str, Any] | None: ...


class DocumentReadService:
    def __init__(self, repository: DocumentReadRepository) -> None:
        self.repository = repository

    def is_ready(self) -> bool:
        return self.repository.is_ready()

    def is_grouping_ready(self) -> bool:
        return self.repository.is_grouping_ready()

    def list_documents(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if limit < 1 or limit > 100 or offset < 0:
            raise ValueError("Invalid document pagination")
        items = self.repository.list(limit=limit, offset=offset)
        summary = self.repository.summary()
        return {
            "items": items,
            "total": summary["total"],
            "pending": summary["pending"],
            "limit": limit,
            "offset": offset,
        }

    def get_document(self, document_id: str) -> dict[str, Any]:
        document = self.repository.get(document_id)
        if document is None:
            raise DocumentNotFound(document_id)
        # Storage keys are private adapter details. The remote blob service is
        # not connected yet, so clients receive metadata with no content URL.
        document = dict(document)
        document.pop("storage_key", None)
        document["content_url"] = None
        return document


__all__ = ["DocumentReadRepository", "DocumentReadService"]
