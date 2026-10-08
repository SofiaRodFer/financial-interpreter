"""Compose document use cases with owner-scoped PostgreSQL and blob storage."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from ...connectors.extraction.local_documents import (
    ExtractionResult,
)
from ...infrastructure.file_store import DocumentBlobStorePort
from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.document_service_factory import DocumentServiceFactory
from ...modules.documents.service import DocumentService
from .document_reads import PostgresDocumentRepository
from .session import PostgresDatabase


class DocumentBlobStoreFactory(Protocol):
    def for_principal(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentBlobStorePort: ...


class PostgresDocumentServiceFactory(DocumentServiceFactory):
    """Build the shared document use case with the caller's trusted owner ID."""

    def __init__(
        self,
        database: PostgresDatabase,
        blob_stores: DocumentBlobStoreFactory,
        *,
        extractor: Callable[[Path, str], ExtractionResult] | None = None,
    ) -> None:
        self._database = database
        self._blob_stores = blob_stores
        self._extractor = extractor

    def document_service(self, principal: AuthenticatedPrincipal) -> DocumentService:
        repository = PostgresDocumentRepository(self._database, principal.owner_id)
        blob_store = self._blob_stores.for_principal(principal)
        return DocumentService(repository, blob_store, extractor=self._extractor)


__all__ = ["DocumentBlobStoreFactory", "PostgresDocumentServiceFactory"]
