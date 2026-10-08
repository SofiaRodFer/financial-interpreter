"""Owner-scoped persistence for immutable Drive move preview snapshots."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from ...modules.documents.drive_move_plans import DriveMovePlanItem
from ...modules.documents.drive_move_service import (
    DriveMovePlanConflict as DomainPlanConflict,
)
from .session import PostgresDatabase

if TYPE_CHECKING:
    from psycopg import Connection


class DriveMovePlanConflict(DomainPlanConflict):
    """A plan identifier was reused or its document snapshot is stale."""


class PostgresDriveMovePlanStore:
    """Persist and retrieve exact preview snapshots under one trusted owner."""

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
        self.clock = clock

    def is_ready(self) -> bool:
        with self.database.owner_transaction(self.owner_id) as connection:
            return bool(
                connection.execute(
                    "SELECT to_regclass('docstore.drive_move_plans') IS NOT NULL"
                ).fetchone()[0]
            )

    def create(
        self, plan: DriveMovePlanItem, *, now: datetime | None = None
    ) -> tuple[DriveMovePlanItem, bool]:
        if plan.created_by != str(self.owner_id):
            raise PermissionError("O plano precisa pertencer ao principal ativo")
        moment = _timestamp(now or self.clock())
        if moment < plan.created_at or moment >= plan.expires_at:
            raise DriveMovePlanConflict(
                "O plano está vencido ou ainda não está vigente"
            )

        snapshot = plan.to_record()
        snapshot_json = json.dumps(
            snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        with self.database.owner_transaction(self.owner_id) as connection:
            self._validate_document_snapshot(connection, plan)
            inserted = connection.execute(
                """INSERT INTO docstore.drive_move_plans(
                       owner_id,plan_id,plan_item_id,plan_hash,document_id,
                       document_revision,created_by,created_at,expires_at,snapshot_json
                   ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                   ON CONFLICT (owner_id,plan_id,plan_item_id) DO NOTHING
                   RETURNING plan_hash""",
                (
                    self.owner_id,
                    plan.plan_id,
                    plan.plan_item_id,
                    plan.plan_hash,
                    plan.document_id,
                    plan.document_revision,
                    self.owner_id,
                    plan.created_at,
                    plan.expires_at,
                    snapshot_json,
                ),
            ).fetchone()
            if inserted is not None:
                return plan, True
            existing = connection.execute(
                """SELECT plan_hash,snapshot_json
                   FROM docstore.drive_move_plans
                   WHERE owner_id=%s AND plan_id=%s AND plan_item_id=%s""",
                (self.owner_id, plan.plan_id, plan.plan_item_id),
            ).fetchone()
            if (
                existing is None
                or existing[0].strip() != plan.plan_hash
                or existing[1] != snapshot
            ):
                raise DriveMovePlanConflict("O item já tem outro snapshot de plano")
            return plan, False

    def get(self, plan_id: str, plan_item_id: str) -> DriveMovePlanItem | None:
        with self.database.owner_transaction(self.owner_id) as connection:
            row = connection.execute(
                """SELECT snapshot_json FROM docstore.drive_move_plans
                   WHERE owner_id=%s AND plan_id=%s AND plan_item_id=%s""",
                (self.owner_id, plan_id, plan_item_id),
            ).fetchone()
        if row is None:
            return None
        try:
            return DriveMovePlanItem.from_record(row[0])
        except (TypeError, ValueError):
            raise DriveMovePlanConflict(
                "O snapshot de plano persistido está inválido"
            ) from None

    def _validate_document_snapshot(
        self, connection: Connection, plan: DriveMovePlanItem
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
            (self.owner_id, plan.document_id),
        ).fetchone()
        if row is None or int(row[0]) != plan.document_revision:
            raise DriveMovePlanConflict("A revisão mudou desde a prévia do plano")
        if (
            row[1] != plan.blob.storage_key
            or row[2] != plan.blob.sha256
            or int(row[3]) != plan.blob.size_bytes
            or row[4] != plan.blob.detected_mime
            or row[5] != plan.blob.name
        ):
            raise DriveMovePlanConflict("O blob mudou desde a prévia do plano")


def _timestamp(value: datetime) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("O instante do plano precisa ter timezone")
    return value.astimezone(UTC).replace(microsecond=0)


__all__ = ["DriveMovePlanConflict", "PostgresDriveMovePlanStore"]
