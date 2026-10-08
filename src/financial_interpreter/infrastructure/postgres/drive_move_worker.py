"""Compose owner-scoped PostgreSQL workers for approved Drive moves."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from ...infrastructure.worker import PersistedJobWorker
from ...modules.documents.drive_move_jobs import (
    ApprovedDriveMove,
    DriveMoveJobHandler,
)
from ...modules.documents.drive_move_service import DriveMoveConnectionProvider
from .drive_move_approvals import PostgresDriveMoveApprovalStore
from .job_store import PostgresJobStore
from .session import PostgresDatabase


class PostgresDriveMoveWorkerFactory:
    """Build a worker limited to one trusted document owner.

    A separate worker must be built for each owner. The application role uses
    RLS and cannot enumerate jobs belonging to other owners. Construction is
    side-effect free; the worker starts only when its caller runs it.
    """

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

    def create(
        self,
        owner_id: UUID | str,
        worker_id: str,
        *,
        lease_seconds: int = 60,
        heartbeat_seconds: int = 15,
        max_attempts: int = 5,
        idle_seconds: float = 2.0,
    ) -> PersistedJobWorker:
        try:
            authenticated_owner = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id precisa ser um UUID válido") from None

        jobs = PostgresJobStore(self._database, authenticated_owner)
        approvals = PostgresDriveMoveApprovalStore(
            self._database, authenticated_owner, clock=self._clock
        )

        def approval_is_current(
            requested_owner: UUID, command: ApprovedDriveMove
        ) -> bool:
            return requested_owner == authenticated_owner and approvals.is_current(
                command, now=self._clock()
            )

        def authorize_write(requested_owner: UUID, command: ApprovedDriveMove) -> bool:
            return requested_owner == authenticated_owner and approvals.authorize_write(
                command, now=self._clock()
            )

        handler = DriveMoveJobHandler(
            owner_id=authenticated_owner,
            target_for_owner=self._connections.resolve,
            approval_is_current=approval_is_current,
            authorize_write=authorize_write,
            clock=self._clock,
        )
        return PersistedJobWorker(
            jobs,
            {"execute_plan": handler},
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            heartbeat_seconds=heartbeat_seconds,
            max_attempts=max_attempts,
            idle_seconds=idle_seconds,
            clock=self._clock,
            job_kinds={"execute_plan"},
        )


__all__ = ["PostgresDriveMoveWorkerFactory"]
