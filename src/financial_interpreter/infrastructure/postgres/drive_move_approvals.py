"""Owner-scoped approval snapshots for durable Drive move jobs."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from ...infrastructure.job_store import Job
from ...modules.documents.drive_move_jobs import ApprovedDriveMove
from ...modules.documents.drive_move_plans import DriveMovePlanItem
from ...modules.documents.drive_move_service import (
    DriveMovePlanConflict as DomainPlanConflict,
)
from .job_store import PostgresJobStore
from .session import PostgresDatabase

if TYPE_CHECKING:
    from psycopg import Connection


class DriveMoveApprovalConflict(DomainPlanConflict):
    """The document or approved operation no longer matches its snapshot."""


class PostgresDriveMoveApprovalStore:
    """Persist exact move approvals and jobs in the same owner transaction."""

    def __init__(
        self,
        database: PostgresDatabase,
        owner_id: UUID | str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        try:
            self.owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id precisa ser um UUID válido") from None
        self.database = database
        self.jobs = PostgresJobStore(database, self.owner_id)
        self.clock = clock

    def approve_and_enqueue(
        self,
        command: ApprovedDriveMove,
        *,
        now: datetime | None = None,
    ) -> tuple[Job, bool]:
        """Record the authenticated user's exact approval and enqueue atomically."""
        moment = _timestamp(now or datetime.now(UTC))
        if command.approved_by != str(self.owner_id):
            raise PermissionError("A aprovação precisa pertencer ao principal ativo")
        if moment < command.approved_at or moment >= command.approval_expires_at:
            raise DriveMoveApprovalConflict("A aprovação está vencida ou não vigente")

        with self.database.owner_transaction(self.owner_id) as connection:
            self._validate_plan_snapshot(connection, command, moment)
            self._validate_document_snapshot(connection, command)
            snapshot = command.to_payload()
            inserted = connection.execute(
                """INSERT INTO docstore.drive_move_approvals(
                       owner_id,id,plan_id,plan_item_id,plan_hash,document_id,
                       document_revision,approved_by,approved_at,expires_at,snapshot_json
                   ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                   ON CONFLICT (owner_id,plan_id,plan_item_id) DO NOTHING
                   RETURNING id""",
                (
                    self.owner_id,
                    command.approval_id,
                    command.plan_id,
                    command.plan_item_id,
                    command.plan_hash,
                    command.document_id,
                    command.document_revision,
                    self.owner_id,
                    command.approved_at,
                    command.approval_expires_at,
                    _json_payload(snapshot),
                ),
            ).fetchone()
            approval_created = inserted is not None
            if not approval_created:
                existing = connection.execute(
                    """SELECT id,plan_hash,snapshot_json
                       FROM docstore.drive_move_approvals
                       WHERE owner_id=%s AND plan_id=%s AND plan_item_id=%s""",
                    (self.owner_id, command.plan_id, command.plan_item_id),
                ).fetchone()
                if (
                    existing is None
                    or existing[0] != command.approval_id
                    or existing[1].strip() != command.plan_hash
                    or existing[2] != snapshot
                ):
                    raise DriveMoveApprovalConflict(
                        "O item já tem uma aprovação com outro snapshot"
                    )

            job, job_created = self.jobs.enqueue_in_transaction(
                connection,
                "execute_plan",
                snapshot,
                command.idempotency_key,
                now=moment,
            )
            return job, job_created

    def _validate_plan_snapshot(
        self,
        connection: Connection,
        command: ApprovedDriveMove,
        moment: datetime,
    ) -> None:
        row = connection.execute(
            """SELECT plan_hash,snapshot_json
               FROM docstore.drive_move_plans
               WHERE owner_id=%s AND plan_id=%s AND plan_item_id=%s""",
            (self.owner_id, command.plan_id, command.plan_item_id),
        ).fetchone()
        if row is None:
            raise DriveMoveApprovalConflict("A prévia persistida do plano não existe")
        try:
            plan = DriveMovePlanItem.from_record(row[1])
        except (TypeError, ValueError):
            raise DriveMoveApprovalConflict(
                "A prévia persistida do plano está inválida"
            ) from None
        if (
            row[0].strip() != plan.plan_hash
            or not plan.matches_approved_move(command)
            or moment >= plan.expires_at
        ):
            raise DriveMoveApprovalConflict(
                "A aprovação não corresponde à prévia vigente do plano"
            )

    def is_current(
        self, command: ApprovedDriveMove, *, now: datetime | None = None
    ) -> bool:
        """Verify persisted approval and document revision before each Drive write."""
        if command.approved_by != str(self.owner_id):
            return False
        moment = _timestamp(now or self.clock())
        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                """SELECT a.plan_id,a.plan_item_id,a.plan_hash,a.snapshot_json,
                          d.current_revision,a.expires_at,o.started_at
                   FROM docstore.drive_move_approvals a
                   JOIN docstore.documents d
                     ON d.owner_id=a.owner_id AND d.id=a.document_id
                   LEFT JOIN docstore.drive_move_operations o
                     ON o.owner_id=a.owner_id AND o.approval_id=a.id
                   WHERE a.owner_id=%s AND a.id=%s AND a.document_id=%s
                     AND a.document_revision=%s""",
                (
                    self.owner_id,
                    command.approval_id,
                    command.document_id,
                    command.document_revision,
                ),
            ).fetchone()
        if row is None:
            return False
        return (
            row[0] == command.plan_id
            and row[1] == command.plan_item_id
            and row[2].strip() == command.plan_hash
            and row[3] == command.to_payload()
            and int(row[4]) == command.document_revision
            and (moment < row[5] or row[6] is not None)
        )

    def authorize_write(
        self,
        command: ApprovedDriveMove,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Durably mark operation start while approval is valid.

        After the marker commits, the exact same item can resume and reconcile
        even if the short approval window expires during a remote write.
        """
        if command.approved_by != str(self.owner_id):
            return False
        moment = _timestamp(now or datetime.now(UTC))
        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                """SELECT a.plan_id,a.plan_item_id,a.plan_hash,a.snapshot_json,
                          d.current_revision,a.expires_at,o.started_at
                   FROM docstore.drive_move_approvals a
                   JOIN docstore.documents d
                     ON d.owner_id=a.owner_id AND d.id=a.document_id
                   LEFT JOIN docstore.drive_move_operations o
                     ON o.owner_id=a.owner_id AND o.approval_id=a.id
                   WHERE a.owner_id=%s AND a.id=%s AND a.document_id=%s
                     AND a.document_revision=%s
                   FOR UPDATE OF d""",
                (
                    self.owner_id,
                    command.approval_id,
                    command.document_id,
                    command.document_revision,
                ),
            ).fetchone()
            if (
                row is None
                or row[0] != command.plan_id
                or row[1] != command.plan_item_id
                or row[2].strip() != command.plan_hash
                or row[3] != command.to_payload()
                or int(row[4]) != command.document_revision
            ):
                return False
            if moment >= row[5] and row[6] is None:
                return False
            connection.execute(
                """INSERT INTO docstore.drive_move_operations
                   (owner_id,approval_id,started_at)
                   VALUES (%s,%s,%s)
                   ON CONFLICT (owner_id,approval_id) DO NOTHING""",
                (self.owner_id, command.approval_id, moment),
            )
            return True

    def _validate_document_snapshot(
        self, connection: Connection, command: ApprovedDriveMove
    ) -> None:
        row = connection.execute(
            """SELECT d.current_revision,b.storage_key,b.sha256,b.size_bytes,
                      b.detected_mime,d.primary_original_name
               FROM docstore.documents d
               JOIN docstore.document_blobs b
                 ON b.owner_id=d.owner_id AND b.id=d.blob_id
               JOIN docstore.document_revisions r
                 ON r.owner_id=d.owner_id AND r.document_id=d.id
                AND r.revision=d.current_revision
               WHERE d.owner_id=%s AND d.id=%s
               FOR UPDATE OF d""",
            (self.owner_id, command.document_id),
        ).fetchone()
        if row is None or int(row[0]) != command.document_revision:
            raise DriveMoveApprovalConflict(
                "A revisão documental mudou desde a prévia do plano"
            )
        if (
            row[1] != command.blob.storage_key
            or row[2] != command.blob.sha256
            or int(row[3]) != command.blob.size_bytes
            or row[4] != command.blob.detected_mime
            or row[5] != command.blob.name
        ):
            raise DriveMoveApprovalConflict(
                "O blob documental mudou desde a prévia do plano"
            )


def _timestamp(value: datetime) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("O instante da aprovação precisa ter timezone")
    return value.astimezone(UTC).replace(microsecond=0)


def _json_payload(value: dict[str, object]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


__all__ = ["DriveMoveApprovalConflict", "PostgresDriveMoveApprovalStore"]
