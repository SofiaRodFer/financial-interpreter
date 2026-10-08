"""Compose an owner-scoped hosted worker for remote document intake."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from ...infrastructure.worker import PersistedJobWorker
from ...modules.authentication import AuthenticatedPrincipal
from ...modules.documents.document_service_factory import DocumentServiceFactory
from ...modules.documents.remote_ingest_jobs import (
    DocumentStagingStorePort,
    RemoteDocumentIngestJobHandler,
)
from .document_intakes import PostgresDocumentIntakeStore
from .job_store import PostgresJobStore
from .session import PostgresDatabase


class PostgresDocumentIntakeWorkerFactory:
    """Build a worker whose receipts, jobs, and Drive service share one owner.

    The caller supplies a staging adapter configured for its private OCI bucket
    and a document service factory backed by the hosted Drive connection. The
    factory is side-effect free; the loop starts only when explicitly run.
    """

    def __init__(
        self,
        database: PostgresDatabase,
        staging: DocumentStagingStorePort,
        document_services: DocumentServiceFactory,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._database = database
        self._staging = staging
        self._document_services = document_services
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

        principal = AuthenticatedPrincipal(authenticated_owner)
        receipts = PostgresDocumentIntakeStore(
            self._database, authenticated_owner, clock=self._clock
        )
        jobs = PostgresJobStore(self._database, authenticated_owner)
        documents = self._document_services.document_service(principal)
        handler = RemoteDocumentIngestJobHandler(
            receipts,
            self._staging,
            documents,
        )
        return PersistedJobWorker(
            jobs,
            {"ingest_remote": handler},
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            heartbeat_seconds=heartbeat_seconds,
            max_attempts=max_attempts,
            idle_seconds=idle_seconds,
            clock=self._clock,
            job_kinds={"ingest_remote"},
        )


__all__ = ["PostgresDocumentIntakeWorkerFactory"]
