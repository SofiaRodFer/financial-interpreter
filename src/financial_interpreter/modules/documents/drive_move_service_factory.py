"""Factory port for owner-scoped Drive move planning and approval."""

from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .drive_move_service import DriveMovePlanService


class DriveMovePlanServiceFactory(Protocol):
    def drive_move_plan_service(
        self, principal: AuthenticatedPrincipal
    ) -> DriveMovePlanService: ...


__all__ = ["DriveMovePlanServiceFactory"]
