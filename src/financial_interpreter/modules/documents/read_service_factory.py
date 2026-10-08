"""Factory port for request-scoped document read services."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .read_service import DocumentReadService


class DocumentReadServiceFactory(Protocol):
    def document_read_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentReadService: ...


__all__ = ["DocumentReadServiceFactory"]
