"""Request-scoped factory for PostgreSQL document review use cases."""

from __future__ import annotations

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.classification_service import DocumentClassificationService
from ...modules.documents.classification_service_factory import (
    DocumentClassificationServiceFactory,
)
from .document_reads import PostgresDocumentRepository
from .session import PostgresDatabase


class PostgresDocumentClassificationServiceFactory(
    DocumentClassificationServiceFactory
):
    def __init__(self, database: PostgresDatabase) -> None:
        self._database = database

    def document_classification_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentClassificationService:
        return DocumentClassificationService(
            PostgresDocumentRepository(self._database, principal.owner_id)
        )


__all__ = ["PostgresDocumentClassificationServiceFactory"]
