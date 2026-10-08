"""Request-scoped factory for owner-scoped document intake use cases."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .intake_service import DocumentIntakeService


class DocumentIntakeServiceFactory(Protocol):
    def document_intake_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentIntakeService: ...


__all__ = ["DocumentIntakeServiceFactory"]
