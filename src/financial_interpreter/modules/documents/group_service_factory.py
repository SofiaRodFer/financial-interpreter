"""Factory port for owner-scoped document group services."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .groups import DocumentGroupService


class DocumentGroupServiceFactory(Protocol):
    def document_group_service(
        self, principal: AuthenticatedPrincipal
    ) -> DocumentGroupService: ...


__all__ = ["DocumentGroupServiceFactory"]
