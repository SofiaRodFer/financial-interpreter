"""Request-scoped factory for the PostgreSQL document read use case."""

from __future__ import annotations

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.read_service import DocumentReadService
from ...modules.documents.read_service_factory import DocumentReadServiceFactory
from .document_reads import PostgresDocumentReadRepository
from .session import PostgresDatabase


class PostgresDocumentReadServiceFactory(DocumentReadServiceFactory):
    def __init__(self, database: PostgresDatabase) -> None:
        self._database = database

    def document_read_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentReadService:
        return DocumentReadService(
            PostgresDocumentReadRepository(self._database, principal.owner_id)
        )


__all__ = ["PostgresDocumentReadServiceFactory"]
