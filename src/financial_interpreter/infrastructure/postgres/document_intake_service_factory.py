"""PostgreSQL composition for authenticated document intake requests."""

from __future__ import annotations

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.intake_service import (
    DocumentIntakeService,
    IntakeStagingStore,
)
from ...modules.documents.intake_service_factory import DocumentIntakeServiceFactory
from .document_intakes import PostgresDocumentIntakeStore
from .session import PostgresDatabase


class PostgresDocumentIntakeServiceFactory(DocumentIntakeServiceFactory):
    def __init__(
        self,
        database: PostgresDatabase,
        staging: IntakeStagingStore,
    ) -> None:
        self._database = database
        self._staging = staging

    def document_intake_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentIntakeService:
        return DocumentIntakeService(
            PostgresDocumentIntakeStore(self._database, principal.owner_id),
            self._staging,
        )


__all__ = ["PostgresDocumentIntakeServiceFactory"]
