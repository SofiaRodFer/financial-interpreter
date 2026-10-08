"""Request-scoped document services for the authenticated principal."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .rule_drafts import DocumentRuleDraftService
from .targets import DocumentTargetService


class DocumentTargetServiceFactory(Protocol):
    def document_target_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentTargetService: ...

    def document_rule_draft_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentRuleDraftService: ...


__all__ = ["DocumentTargetServiceFactory"]
