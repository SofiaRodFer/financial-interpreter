"""Request-scoped document services for the authenticated principal."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .targets import DocumentTargetService


class DocumentTargetServiceFactory(Protocol):
    def document_target_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentTargetService: ...


__all__ = ["DocumentTargetServiceFactory"]
