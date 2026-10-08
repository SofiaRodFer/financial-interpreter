"""Factory port for owner-scoped document classification services."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .classification_service import DocumentClassificationService


class DocumentClassificationServiceFactory(Protocol):
    def document_classification_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentClassificationService: ...


__all__ = ["DocumentClassificationServiceFactory"]
