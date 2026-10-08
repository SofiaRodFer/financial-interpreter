"""Compose Drive move planning services for authenticated PostgreSQL owners."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.drive_move_service import (
    DriveMoveConnectionProvider,
    DriveMovePlanService,
)
from ...modules.documents.drive_move_service_factory import (
    DriveMovePlanServiceFactory,
)
from .document_reads import PostgresDocumentReadRepository
from .document_targets import PostgresDocumentTargetRepository
from .drive_move_approvals import PostgresDriveMoveApprovalStore
from .drive_move_plans import PostgresDriveMovePlanStore
from .session import PostgresDatabase


class PostgresDriveMovePlanServiceFactory(DriveMovePlanServiceFactory):
    """Resolve all persistence adapters from the principal on each request."""

    def __init__(
        self,
        database: PostgresDatabase,
        connections: DriveMoveConnectionProvider,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database = database
        self._connections = connections
        self._clock = clock

    def drive_move_plan_service(
        self, principal: AuthenticatedPrincipal
    ) -> DriveMovePlanService:
        owner_id = principal.owner_id
        return DriveMovePlanService(
            owner_id=owner_id,
            documents=PostgresDocumentReadRepository(self._database, owner_id),
            targets=PostgresDocumentTargetRepository(self._database, owner_id),
            connections=self._connections,
            plans=PostgresDriveMovePlanStore(
                self._database, owner_id, clock=self._clock
            ),
            approvals=PostgresDriveMoveApprovalStore(
                self._database, owner_id, clock=self._clock
            ),
            clock=self._clock,
        )


__all__ = ["PostgresDriveMovePlanServiceFactory"]
