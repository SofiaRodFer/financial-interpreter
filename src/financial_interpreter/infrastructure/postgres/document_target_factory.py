"""Compose hosted document target use cases for each authenticated request."""

from __future__ import annotations

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.rule_drafts import DocumentRuleDraftService
from ...modules.documents.service_factory import DocumentTargetServiceFactory
from ...modules.documents.targets import DocumentTargetService
from .document_rule_drafts import PostgresDocumentRuleDraftRepository
from .document_targets import PostgresDocumentTargetRepository
from .session import PostgresDatabase


class PostgresDocumentTargetServiceFactory(DocumentTargetServiceFactory):
    __slots__ = ("_database",)

    def __init__(self, database: PostgresDatabase) -> None:
        self._database = database

    def document_target_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentTargetService:
        return DocumentTargetService(
            PostgresDocumentTargetRepository(self._database, principal.owner_id)
        )

    def document_rule_draft_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentRuleDraftService:
        return DocumentRuleDraftService(
            PostgresDocumentRuleDraftRepository(self._database, principal.owner_id)
        )


__all__ = ["PostgresDocumentTargetServiceFactory"]
