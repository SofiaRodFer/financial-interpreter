"""Compose PostgreSQL document group use cases for authenticated requests."""

from __future__ import annotations

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.group_service_factory import DocumentGroupServiceFactory
from ...modules.documents.groups import DocumentGroupService
from .document_groups import PostgresDocumentGroupRepository
from .session import PostgresDatabase


class PostgresDocumentGroupServiceFactory(DocumentGroupServiceFactory):
    def __init__(self, database: PostgresDatabase) -> None:
        self._database = database

    def document_group_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentGroupService:
        return DocumentGroupService(
            PostgresDocumentGroupRepository(self._database, principal.owner_id)
        )


__all__ = ["PostgresDocumentGroupServiceFactory"]
