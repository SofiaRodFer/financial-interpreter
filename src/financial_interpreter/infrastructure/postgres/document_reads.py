"""Owner-scoped read queries for the hosted document ledger."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from .session import PostgresDatabase


class PostgresDocumentReadRepository:
    """Read document metadata within the authenticated owner's RLS scope.

    Binary content remains in a separate blob adapter. This repository only
    returns its storage key to trusted server-side callers.
    """

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        try:
            self._owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id must be a valid UUID") from None

    def is_ready(self) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            return bool(
                connection.execute(
                    "SELECT to_regclass('docstore.documents') IS NOT NULL"
                ).fetchone()[0]
            )

    def is_grouping_ready(self) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            return bool(
                connection.execute(
                    "SELECT to_regclass('docstore.document_groups') IS NOT NULL"
                ).fetchone()[0]
            )

    def target_matches_category(self, target_id: str, category: str) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            return (
                connection.execute(
                    """SELECT EXISTS (
                           SELECT 1 FROM docstore.document_targets
                           WHERE id = %s AND category = %s AND active
                       )""",
                    (target_id, category),
                ).fetchone()[0]
                is True
            )

    def list(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        if limit < 1 or limit > 100 or offset < 0:
            raise ValueError("Invalid document pagination")
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """SELECT d.id,d.primary_original_name,d.current_revision,d.ingest_state,
                          d.extraction_state,d.created_at,d.updated_at,b.detected_mime,
                          b.size_bytes,b.sha256,r.values_json,r.field_origins_json,
                          (SELECT COUNT(*) FROM docstore.document_sources s
                           WHERE s.owner_id=d.owner_id AND s.document_id=d.id)
                   FROM docstore.documents d
                   JOIN docstore.document_blobs b
                     ON b.owner_id=d.owner_id AND b.id=d.blob_id
                   LEFT JOIN docstore.document_revisions r
                     ON r.owner_id=d.owner_id AND r.document_id=d.id
                    AND r.revision=d.current_revision
                   ORDER BY d.updated_at DESC,d.id
                   LIMIT %s OFFSET %s""",
                (limit, offset),
            ).fetchall()
        return [self._serialize(row) for row in rows]

    def summary(self) -> dict[str, int]:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """SELECT COUNT(*)::integer,
                          COUNT(*) FILTER (
                              WHERE r.values_json -> 'confirmed'
                                    IS DISTINCT FROM 'true'::jsonb
                          )::integer
                   FROM docstore.documents d
                   JOIN docstore.document_revisions r
                     ON r.owner_id=d.owner_id AND r.document_id=d.id
                    AND r.revision=d.current_revision"""
            ).fetchone()
        return {"total": int(row[0]), "pending": int(row[1])}

    def get(self, document_id: str) -> dict[str, Any] | None:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """SELECT d.id,d.primary_original_name,d.current_revision,d.ingest_state,
                          d.extraction_state,d.created_at,d.updated_at,b.detected_mime,
                          b.size_bytes,b.sha256,r.values_json,r.field_origins_json,
                          (SELECT COUNT(*) FROM docstore.document_sources s
                           WHERE s.owner_id=d.owner_id AND s.document_id=d.id),
                          b.storage_key,
                          (SELECT e.output_json FROM docstore.document_extractions e
                           WHERE e.owner_id=d.owner_id AND e.document_id=d.id
                           ORDER BY e.started_at DESC,e.id DESC LIMIT 1),
                          (SELECT dd.id FROM docstore.document_decisions dd
                           WHERE dd.owner_id=d.owner_id AND dd.document_id=d.id
                             AND dd.document_revision=d.current_revision
                           ORDER BY dd.created_at DESC,dd.id DESC LIMIT 1),
                          (SELECT dd.result_json FROM docstore.document_decisions dd
                           WHERE dd.owner_id=d.owner_id AND dd.document_id=d.id
                             AND dd.document_revision=d.current_revision
                           ORDER BY dd.created_at DESC,dd.id DESC LIMIT 1),
                          (SELECT da.approval_kind
                           FROM docstore.document_decisions dd
                           JOIN docstore.document_approvals da
                             ON da.owner_id=dd.owner_id AND da.decision_id=dd.id
                           WHERE dd.owner_id=d.owner_id AND dd.document_id=d.id
                             AND dd.document_revision=d.current_revision
                           ORDER BY da.approved_at DESC,da.id DESC LIMIT 1)
                   FROM docstore.documents d
                   JOIN docstore.document_blobs b
                     ON b.owner_id=d.owner_id AND b.id=d.blob_id
                   LEFT JOIN docstore.document_revisions r
                     ON r.owner_id=d.owner_id AND r.document_id=d.id
                    AND r.revision=d.current_revision
                   WHERE d.id=%s""",
                (document_id,),
            ).fetchone()
        if row is None:
            return None
        item = self._serialize(row[:13])
        item["storage_key"] = row[13]
        extraction = _json_value(row[14], {})
        item["extracted_fields"] = extraction.get("fields", [])
        item["decision"] = (
            {
                "id": row[15],
                "result": _json_value(row[16], {}),
                "approval_kind": row[17],
            }
            if row[15]
            else None
        )
        item["bill_payment_groups"] = self.groups_for_document(document_id)
        return item

    def groups_for_document(self, document_id: str) -> list[dict[str, Any]]:
        if not self.is_grouping_ready():
            return []
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """SELECT g.id,g.revision,g.account_id,g.competence,g.status,
                          m.document_id,m.role,m.added_at,d.primary_original_name,
                          d.current_revision,r.values_json
                   FROM docstore.document_group_members mine
                   JOIN docstore.document_groups g
                     ON g.owner_id=mine.owner_id AND g.id=mine.group_id
                   JOIN docstore.document_group_members m
                     ON m.owner_id=g.owner_id AND m.group_id=g.id
                    AND m.removed_at IS NULL
                   JOIN docstore.documents d
                     ON d.owner_id=m.owner_id AND d.id=m.document_id
                   JOIN docstore.document_revisions r
                     ON r.owner_id=d.owner_id AND r.document_id=d.id
                    AND r.revision=d.current_revision
                   WHERE mine.document_id=%s AND mine.removed_at IS NULL
                     AND g.status='active'
                   ORDER BY g.created_at,g.id,m.added_at,m.id""",
                (document_id,),
            ).fetchall()
        groups: dict[str, dict[str, Any]] = {}
        for row in rows:
            group_id = str(row[0])
            group = groups.setdefault(
                group_id,
                {
                    "id": group_id,
                    "revision": int(row[1]),
                    "kind": "bill_payment",
                    "account_id": row[2],
                    "competence": row[3],
                    "status": row[4],
                    "members": [],
                },
            )
            values = _json_object(row[10])
            group["members"].append(
                {
                    "document_id": row[5],
                    "name": row[8],
                    "revision": int(row[9]),
                    "role": row[6],
                    "document_type": values.get("document_type", "unknown"),
                    "target_id": values.get("target_id", ""),
                    "target_name": values.get("target_name", ""),
                    "competence": values.get("competence", ""),
                }
            )
        return list(groups.values())

    @staticmethod
    def _serialize(row: tuple[Any, ...]) -> dict[str, Any]:
        values = _json_object(row[10])
        origins = _json_object(row[11])
        category = values.get("category") or "Outros"
        period = (
            values.get("competence")
            if category == "Contas"
            else values.get("organization_period")
        )
        return {
            "id": row[0],
            "name": row[1],
            "mime_type": row[7],
            "size_bytes": row[8],
            "sha256": row[9],
            "revision": row[2],
            "ingest_state": row[3],
            "extraction_state": row[4],
            "created_at": row[5],
            "updated_at": row[6],
            "source_count": row[12],
            "classification": {**values, "period": period or ""},
            "field_origins": origins,
        }


def _json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (str, bytes, bytearray)):
        return json.loads(value)
    return value


def _json_object(value: Any) -> dict[str, Any]:
    decoded = _json_value(value, {})
    return decoded if isinstance(decoded, dict) else {}


__all__ = ["PostgresDocumentReadRepository"]
