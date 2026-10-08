"""Owner-scoped read queries for the hosted document ledger."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from ...connectors.extraction.local_documents import (
    EXTRACTOR_ID,
    EXTRACTOR_VERSION,
    ExtractionResult,
    suggested_values,
)
from ...infrastructure.file_store import BlobReference
from ...modules.documents.decision_payload import classification_decision_payload
from ...modules.documents.errors import (
    DocumentNotFound,
    DocumentRevisionConflict,
    InvalidDocumentGroup,
)
from ...modules.documents.groups import DocumentGroupRepository
from ...modules.documents.repository_port import DocumentSourceKind
from ...modules.documents.values import bill_payment_role, normalize_document_amount
from .document_groups import PostgresDocumentGroupRepository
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
                    """SELECT to_regclass('docstore.document_groups') IS NOT NULL
                              AND to_regclass('docstore.document_group_members') IS NOT NULL
                              AND to_regclass('docstore.document_revisions') IS NOT NULL
                              AND to_regclass('docstore.idx_docstore_group_active_document') IS NOT NULL
                              AND to_regclass('docstore.idx_docstore_group_active_bill') IS NOT NULL"""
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


class PostgresDocumentRepository(
    PostgresDocumentReadRepository, DocumentGroupRepository
):
    """Read and ingest document metadata after the blob adapter stores bytes."""

    def _group_repository(self) -> PostgresDocumentGroupRepository:
        return PostgresDocumentGroupRepository(self._database, self._owner_id)

    def is_grouping_ready(self) -> bool:
        return self._group_repository().is_grouping_ready()

    def create_bill_payment_group(
        self,
        primary_document_id: str,
        related_document_id: str,
        *,
        expected_primary_revision: int,
        expected_related_revision: int,
    ) -> dict[str, Any]:
        return self._group_repository().create_bill_payment_group(
            primary_document_id,
            related_document_id,
            expected_primary_revision=expected_primary_revision,
            expected_related_revision=expected_related_revision,
        )

    def add_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_anchor_revision: int,
        expected_related_revision: int,
        expected_group_revision: int,
    ) -> dict[str, Any]:
        return self._group_repository().add_bill_payment_member(
            anchor_document_id,
            group_id,
            related_document_id,
            expected_anchor_revision=expected_anchor_revision,
            expected_related_revision=expected_related_revision,
            expected_group_revision=expected_group_revision,
        )

    def remove_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_group_revision: int,
    ) -> dict[str, Any]:
        return self._group_repository().remove_bill_payment_member(
            anchor_document_id,
            group_id,
            related_document_id,
            expected_group_revision=expected_group_revision,
        )

    def record_upload(
        self,
        blob: BlobReference,
        original_name: str,
        extraction: ExtractionResult,
        *,
        source_kind: DocumentSourceKind = "local_upload",
        external_key: str | None = None,
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        moment = datetime.now(UTC).isoformat(timespec="seconds")
        proposed_document_id = str(uuid4())
        proposed_blob_id = str(uuid4())
        proposed_source_id = str(uuid4())
        proposed_extraction_id = str(uuid4())
        source_key = external_key or f"local-profile:upload:{blob.sha256}"
        values, field_origins = suggested_values(extraction)
        duplicate = False

        with self._database.owner_transaction(self._owner_id) as connection:
            inserted_blob = connection.execute(
                """INSERT INTO docstore.document_blobs
                   (owner_id,id,sha256,size_bytes,detected_mime,storage_key,created_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (owner_id,sha256) DO NOTHING
                   RETURNING id""",
                (
                    self._owner_id,
                    proposed_blob_id,
                    blob.sha256,
                    blob.size_bytes,
                    blob.detected_mime,
                    blob.storage_key,
                    moment,
                ),
            ).fetchone()
            if inserted_blob is not None:
                blob_id = str(inserted_blob[0])
            else:
                existing_blob = connection.execute(
                    """SELECT id FROM docstore.document_blobs
                       WHERE owner_id=%s AND sha256=%s""",
                    (self._owner_id, blob.sha256),
                ).fetchone()
                if existing_blob is None:
                    raise RuntimeError("The document blob could not be resolved")
                blob_id = str(existing_blob[0])

            existing_document = connection.execute(
                """SELECT id FROM docstore.documents
                   WHERE owner_id=%s AND blob_id=%s""",
                (self._owner_id, blob_id),
            ).fetchone()
            duplicate = existing_document is not None
            if duplicate:
                document_id = str(existing_document[0])
            else:
                document_id = proposed_document_id
                connection.execute(
                    """INSERT INTO docstore.documents
                       (owner_id,id,blob_id,primary_original_name,current_revision,
                        ingest_state,extraction_state,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,1,'stored',%s,%s,%s)""",
                    (
                        self._owner_id,
                        document_id,
                        blob_id,
                        original_name,
                        extraction.status,
                        moment,
                        moment,
                    ),
                )
                connection.execute(
                    """INSERT INTO docstore.document_revisions
                       (owner_id,document_id,revision,values_json,field_origins_json,
                        actor,reason,created_at)
                       VALUES (%s,%s,1,%s,%s,'local_ingest',%s,%s)""",
                    (
                        self._owner_id,
                        document_id,
                        Jsonb(values),
                        Jsonb(field_origins),
                        "Leitura local inicial",
                        moment,
                    ),
                )
                connection.execute(
                    """INSERT INTO docstore.document_extractions
                       (owner_id,id,document_id,extractor_id,extractor_version,
                        input_sha256,status,output_json,started_at,finished_at,error_code)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        self._owner_id,
                        proposed_extraction_id,
                        document_id,
                        EXTRACTOR_ID,
                        EXTRACTOR_VERSION,
                        blob.sha256,
                        extraction.status,
                        Jsonb(json.loads(extraction.as_json())),
                        moment,
                        moment,
                        extraction.error_code,
                    ),
                )

            inserted_source = connection.execute(
                """INSERT INTO docstore.document_sources
                   (owner_id,id,document_id,source_kind,external_key,original_name,
                    received_at,provider_metadata_json)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (owner_id,source_kind,external_key) DO NOTHING
                   RETURNING id""",
                (
                    self._owner_id,
                    proposed_source_id,
                    document_id,
                    source_kind,
                    source_key,
                    original_name,
                    moment,
                    Jsonb({}),
                ),
            ).fetchone()
            if inserted_source is not None:
                connection.execute(
                    """INSERT INTO docstore.audit_events
                       (owner_id,id,entity_type,entity_id,event_type,after_revision,
                        metadata_json,created_at,actor)
                       VALUES (%s,%s,'document',%s,%s,%s,%s,%s,%s)""",
                    (
                        self._owner_id,
                        str(uuid4()),
                        document_id,
                        "source_added_duplicate" if duplicate else "document_ingested",
                        None if duplicate else 1,
                        Jsonb({"source_kind": source_kind, "sha256": blob.sha256}),
                        moment,
                        "local_user" if source_kind == "local_upload" else "system_ingest",
                    ),
                )

        document = self.get(document_id)
        if document is None:
            raise DocumentNotFound("The uploaded document could not be located")
        document["duplicate"] = duplicate
        return document

    def update_classification(
        self,
        document_id: str,
        expected_revision: int,
        payload: dict[str, str],
        rule_suggestion: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        category = payload["category"]
        values = {
            "document_type": payload["document_type"],
            "category": category,
            "target_name": payload["target_name"].strip(),
            "target_id": payload.get("target_id", "").strip(),
            "competence": payload["period"].strip() if category == "Contas" else "",
            "organization_period": (
                payload["period"].strip() if category != "Contas" else ""
            ),
            "amount": normalize_document_amount(payload["amount"]),
            "confirmed": True,
        }
        moment = datetime.now(UTC).isoformat(timespec="seconds")
        changed_fields = list(values)

        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """SELECT d.current_revision,r.values_json,r.field_origins_json
                   FROM docstore.documents d
                   JOIN docstore.document_revisions r
                     ON r.owner_id=d.owner_id AND r.document_id=d.id
                    AND r.revision=d.current_revision
                   WHERE d.id=%s
                   FOR UPDATE OF d""",
                (document_id,),
            ).fetchone()
            if row is None:
                raise DocumentNotFound(document_id)
            current_revision = int(row[0])
            if current_revision != expected_revision:
                raise DocumentRevisionConflict(
                    f"A revisão atual é {current_revision}; recarregue o documento antes de salvar."
                )

            old_values = _json_object(row[1])
            old_origins = _json_object(row[2])
            revision = current_revision + 1
            updated_values = {**old_values, **values}
            membership = connection.execute(
                """SELECT role FROM docstore.document_group_members
                   WHERE document_id=%s AND removed_at IS NULL
                   FOR UPDATE""",
                (document_id,),
            ).fetchone()
            if membership is not None and (
                bill_payment_role(updated_values) != membership[0]
                or updated_values.get("category") != "Contas"
                or old_values.get("target_id", "")
                != updated_values.get("target_id", "")
                or old_values.get("competence", "")
                != updated_values.get("competence", "")
            ):
                raise InvalidDocumentGroup(
                    "Desvincule o documento da cobrança antes de alterar tipo, conta ou competência"
                )

            updated_origins = dict(old_origins)
            for field_name in changed_fields:
                updated_origins[field_name] = {
                    "method": "manual",
                    "quality": "validated",
                    "evidence": None,
                    "confirmed": True,
                }
            connection.execute(
                """INSERT INTO docstore.document_revisions
                   (owner_id,document_id,revision,values_json,field_origins_json,
                    actor,reason,created_at)
                   VALUES (%s,%s,%s,%s,%s,'local_user','Revisão manual',%s)""",
                (
                    self._owner_id,
                    document_id,
                    revision,
                    Jsonb(updated_values),
                    Jsonb(updated_origins),
                    moment,
                ),
            )
            updated = connection.execute(
                """UPDATE docstore.documents
                   SET current_revision=%s,updated_at=%s
                   WHERE owner_id=%s AND id=%s AND current_revision=%s""",
                (
                    revision,
                    moment,
                    self._owner_id,
                    document_id,
                    current_revision,
                ),
            )
            if updated.rowcount != 1:
                raise DocumentRevisionConflict(
                    "O documento mudou durante a revisão; recarregue antes de salvar."
                )

            decision_id = str(uuid4())
            decision_result, ruleset_hash = classification_decision_payload(
                revision,
                updated_values,
                category,
                rule_suggestion,
            )
            extraction = connection.execute(
                """SELECT id FROM docstore.document_extractions
                   WHERE document_id=%s
                   ORDER BY started_at DESC,id DESC LIMIT 1""",
                (document_id,),
            ).fetchone()
            connection.execute(
                """INSERT INTO docstore.document_decisions
                   (owner_id,id,document_id,document_revision,decision_kind,
                    result_json,ruleset_hash,extraction_ids_json,created_at)
                   VALUES (%s,%s,%s,%s,'classification',%s,%s,%s,%s)""",
                (
                    self._owner_id,
                    decision_id,
                    document_id,
                    revision,
                    Jsonb(decision_result),
                    ruleset_hash,
                    Jsonb([extraction[0]] if extraction else []),
                    moment,
                ),
            )
            connection.execute(
                """INSERT INTO docstore.document_approvals
                   (owner_id,id,decision_id,approval_kind,approved_at,actor)
                   VALUES (%s,%s,%s,'human',%s,'local_user')""",
                (self._owner_id, str(uuid4()), decision_id, moment),
            )
            connection.execute(
                """INSERT INTO docstore.audit_events
                   (owner_id,id,entity_type,entity_id,event_type,before_revision,
                    after_revision,metadata_json,created_at,actor)
                   VALUES (%s,%s,'document',%s,'classification_revised',%s,%s,%s,%s,'local_user')""",
                (
                    self._owner_id,
                    str(uuid4()),
                    document_id,
                    current_revision,
                    revision,
                    Jsonb({"fields": changed_fields, "decision_id": decision_id}),
                    moment,
                ),
            )

        updated_document = self.get(document_id)
        if updated_document is None:
            raise DocumentNotFound(document_id)
        return updated_document


def _json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (str, bytes, bytearray)):
        return json.loads(value)
    return value


def _json_object(value: Any) -> dict[str, Any]:
    decoded = _json_value(value, {})
    return decoded if isinstance(decoded, dict) else {}


__all__ = ["PostgresDocumentReadRepository", "PostgresDocumentRepository"]
