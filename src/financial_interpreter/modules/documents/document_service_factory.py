"""Factory port for owner-scoped document application services."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .service import DocumentService


class DocumentServiceFactory(Protocol):
    def document_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentService: ...


__all__ = ["DocumentServiceFactory"]
