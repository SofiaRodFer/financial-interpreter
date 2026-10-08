"""Owner-scoped PostgreSQL writes for confirmed bill-payment groups."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from ...modules.documents.errors import (
    DocumentGroupConflict,
    DocumentGroupRevisionConflict,
    DocumentNotFound,
    DocumentRevisionConflict,
    DocumentSchemaUnavailable,
    InvalidDocumentGroup,
)
from ...modules.documents.groups import (
    DocumentGroupRepository,
    validate_group_classifications,
    validate_group_metadata,
)
from ...modules.documents.values import bill_payment_role
from .session import PostgresDatabase


class PostgresDocumentGroupRepository(DocumentGroupRepository):
    """Write group membership with owner scope, row locks, and audit history."""

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        try:
            self._owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id must be a valid UUID") from None

    def is_grouping_ready(self) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """SELECT to_regclass('docstore.document_groups') IS NOT NULL
                          AND to_regclass('docstore.document_group_members') IS NOT NULL
                          AND to_regclass('docstore.documents') IS NOT NULL
                          AND to_regclass('docstore.document_revisions') IS NOT NULL
                          AND to_regclass('docstore.document_targets') IS NOT NULL
                          AND to_regclass('docstore.audit_events') IS NOT NULL
                          AND to_regclass('docstore.idx_docstore_group_active_document') IS NOT NULL
                          AND to_regclass('docstore.idx_docstore_group_active_bill') IS NOT NULL"""
            ).fetchone()
        return bool(row[0])

    def create_bill_payment_group(
        self,
        primary_document_id: str,
        related_document_id: str,
        *,
        expected_primary_revision: int,
        expected_related_revision: int,
    ) -> dict[str, Any]:
        if primary_document_id == related_document_id:
            raise InvalidDocumentGroup("Escolha dois documentos diferentes")
        group_id = str(uuid4())
        now = _now()
        try:
            with self._database.owner_transaction(self._owner_id) as connection:
                self._require_group_schema(connection)
                documents = self._lock_documents(
                    connection, (primary_document_id, related_document_id)
                )
                primary = self._require_current_document(
                    documents, primary_document_id, expected_primary_revision
                )
                related = self._require_current_document(
                    documents, related_document_id, expected_related_revision
                )
                validate_group_classifications(primary, related)
                occupied = connection.execute(
                    """SELECT document_id FROM docstore.document_group_members
                       WHERE owner_id=%s AND document_id=ANY(%s)
                         AND removed_at IS NULL""",
                    (self._owner_id, [primary_document_id, related_document_id]),
                ).fetchall()
                if occupied:
                    raise DocumentGroupConflict(
                        "Um dos documentos já está vinculado a outra cobrança"
                    )

                bill = primary if primary["role"] == "bill" else related
                connection.execute(
                    """INSERT INTO docstore.document_groups
                       (owner_id,id,group_kind,account_id,competence,revision,status,
                        created_at,updated_at)
                       VALUES (%s,%s,'bill_payment',%s,%s,1,'active',%s,%s)""",
                    (
                        self._owner_id,
                        group_id,
                        bill["values"].get("target_id") or None,
                        bill["values"].get("competence") or None,
                        now,
                        now,
                    ),
                )
                self._insert_member(connection, group_id, primary, now)
                self._insert_member(connection, group_id, related, now)
                self._record_event(
                    connection,
                    group_id,
                    "bill_payment_group_created",
                    0,
                    1,
                    {"document_ids": [primary_document_id, related_document_id]},
                    now,
                )
        except Exception as error:
            _raise_group_unique_conflict(error)
            raise
        return self._group_for_document(primary_document_id, group_id)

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
        if anchor_document_id == related_document_id:
            raise InvalidDocumentGroup("Escolha outro documento para vincular")
        now = _now()
        try:
            with self._database.owner_transaction(self._owner_id) as connection:
                self._require_group_schema(connection)
                group_row = connection.execute(
                    """SELECT revision,account_id,competence,status
                       FROM docstore.document_groups
                       WHERE owner_id=%s AND id=%s FOR UPDATE""",
                    (self._owner_id, group_id),
                ).fetchone()
                if group_row is None or group_row[3] != "active":
                    raise DocumentGroupConflict("A cobrança não está mais ativa")
                current_group_revision = int(group_row[0])
                if current_group_revision != expected_group_revision:
                    raise DocumentGroupRevisionConflict(
                        f"A cobrança mudou para a revisão {current_group_revision}; recarregue os documentos."
                    )

                documents = self._lock_documents(
                    connection, (anchor_document_id, related_document_id)
                )
                anchor = self._require_current_document(
                    documents, anchor_document_id, expected_anchor_revision
                )
                related = self._require_current_document(
                    documents, related_document_id, expected_related_revision
                )
                anchor_member = connection.execute(
                    """SELECT role FROM docstore.document_group_members
                       WHERE owner_id=%s AND group_id=%s AND document_id=%s
                         AND removed_at IS NULL FOR UPDATE""",
                    (self._owner_id, group_id, anchor_document_id),
                ).fetchone()
                if anchor_member is None:
                    raise DocumentGroupConflict(
                        "O documento selecionado não pertence mais a esta cobrança"
                    )
                if not bill_payment_role(anchor["values"]):
                    raise InvalidDocumentGroup(
                        "A classificação do documento principal não permite vínculo"
                    )

                group = {
                    "account_id": group_row[1],
                    "competence": group_row[2],
                }
                validate_group_metadata(group, anchor)
                validate_group_metadata(group, related)
                has_active_bill = connection.execute(
                    """SELECT EXISTS (
                           SELECT 1 FROM docstore.document_group_members
                           WHERE owner_id=%s AND group_id=%s AND role='bill'
                             AND removed_at IS NULL
                       )""",
                    (self._owner_id, group_id),
                ).fetchone()[0]
                if related["role"] == "payment_receipt" and not has_active_bill:
                    raise InvalidDocumentGroup(
                        "Vincule uma fatura ou boleto antes de adicionar outros comprovantes"
                    )
                if related["role"] == "bill" and has_active_bill:
                    raise InvalidDocumentGroup(
                        "Esta cobrança já tem uma fatura ou boleto; anexe outro comprovante"
                    )
                occupied = connection.execute(
                    """SELECT group_id FROM docstore.document_group_members
                       WHERE owner_id=%s AND document_id=%s AND removed_at IS NULL""",
                    (self._owner_id, related_document_id),
                ).fetchone()
                if occupied:
                    raise DocumentGroupConflict(
                        "O documento já está vinculado a outra cobrança"
                    )

                self._insert_member(connection, group_id, related, now)
                revision = current_group_revision + 1
                bill = related if related["role"] == "bill" else anchor
                connection.execute(
                    """UPDATE docstore.document_groups
                       SET account_id=COALESCE(account_id,%s),
                           competence=COALESCE(competence,%s),revision=%s,updated_at=%s
                       WHERE owner_id=%s AND id=%s""",
                    (
                        bill["values"].get("target_id") or None,
                        bill["values"].get("competence") or None,
                        revision,
                        now,
                        self._owner_id,
                        group_id,
                    ),
                )
                self._record_event(
                    connection,
                    group_id,
                    "bill_payment_member_added",
                    current_group_revision,
                    revision,
                    {"document_id": related_document_id, "role": related["role"]},
                    now,
                )
        except Exception as error:
            _raise_group_unique_conflict(error)
            raise
        return self._group_for_document(anchor_document_id, group_id)

    def remove_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_group_revision: int,
    ) -> dict[str, Any]:
        if anchor_document_id == related_document_id:
            raise InvalidDocumentGroup(
                "O documento principal não pode ser removido por esta ação"
            )
        now = _now()
        with self._database.owner_transaction(self._owner_id) as connection:
            self._require_group_schema(connection)
            group_row = connection.execute(
                """SELECT revision,status FROM docstore.document_groups
                   WHERE owner_id=%s AND id=%s FOR UPDATE""",
                (self._owner_id, group_id),
            ).fetchone()
            if group_row is None or group_row[1] != "active":
                raise DocumentGroupConflict("A cobrança não está mais ativa")
            current_revision = int(group_row[0])
            if current_revision != expected_group_revision:
                raise DocumentGroupRevisionConflict(
                    f"A cobrança mudou para a revisão {current_revision}; recarregue os documentos."
                )
            anchor = connection.execute(
                """SELECT 1 FROM docstore.document_group_members
                   WHERE owner_id=%s AND group_id=%s AND document_id=%s
                     AND removed_at IS NULL FOR UPDATE""",
                (self._owner_id, group_id, anchor_document_id),
            ).fetchone()
            related = connection.execute(
                """SELECT role FROM docstore.document_group_members
                   WHERE owner_id=%s AND group_id=%s AND document_id=%s
                     AND removed_at IS NULL FOR UPDATE""",
                (self._owner_id, group_id, related_document_id),
            ).fetchone()
            if anchor is None or related is None:
                raise DocumentGroupConflict("O vínculo já foi alterado ou removido")
            connection.execute(
                """UPDATE docstore.document_group_members SET removed_at=%s
                   WHERE owner_id=%s AND group_id=%s AND document_id=%s
                     AND removed_at IS NULL""",
                (now, self._owner_id, group_id, related_document_id),
            )
            revision = current_revision + 1
            connection.execute(
                """UPDATE docstore.document_groups SET revision=%s,updated_at=%s
                   WHERE owner_id=%s AND id=%s""",
                (revision, now, self._owner_id, group_id),
            )
            self._record_event(
                connection,
                group_id,
                "bill_payment_member_removed",
                current_revision,
                revision,
                {"document_id": related_document_id, "role": related[0]},
                now,
            )
        return self._group_for_document(anchor_document_id, group_id)

    def _require_group_schema(self, connection: Any) -> None:
        row = connection.execute(
            """SELECT to_regclass('docstore.document_groups') IS NOT NULL
                      AND to_regclass('docstore.document_group_members') IS NOT NULL
                      AND to_regclass('docstore.documents') IS NOT NULL
                      AND to_regclass('docstore.document_revisions') IS NOT NULL
                      AND to_regclass('docstore.document_targets') IS NOT NULL
                      AND to_regclass('docstore.audit_events') IS NOT NULL
                      AND to_regclass('docstore.idx_docstore_group_active_document') IS NOT NULL
                      AND to_regclass('docstore.idx_docstore_group_active_bill') IS NOT NULL"""
        ).fetchone()
        if not row or not row[0]:
            raise DocumentSchemaUnavailable(
                "O schema documental ainda não está pronto para agrupar documentos"
            )

    def _lock_documents(
        self, connection: Any, document_ids: tuple[str, str]
    ) -> dict[str, dict[str, Any]]:
        rows = connection.execute(
            """SELECT d.id,d.current_revision,r.values_json
               FROM docstore.documents d
               JOIN docstore.document_revisions r
                 ON r.owner_id=d.owner_id AND r.document_id=d.id
                AND r.revision=d.current_revision
               WHERE d.owner_id=%s AND d.id=ANY(%s)
               ORDER BY d.id FOR UPDATE OF d""",
            (self._owner_id, list(document_ids)),
        ).fetchall()
        documents = {}
        for row in rows:
            document_id = str(row[0])
            values = _json_object(row[2])
            documents[document_id] = {
                "id": document_id,
                "revision": int(row[1]),
                "values": values,
                "role": bill_payment_role(values),
            }
        for document_id in document_ids:
            if document_id not in documents:
                raise DocumentNotFound(document_id)
        return documents

    @staticmethod
    def _require_current_document(
        documents: dict[str, dict[str, Any]],
        document_id: str,
        expected_revision: int,
    ) -> dict[str, Any]:
        document = documents[document_id]
        if document["revision"] != expected_revision:
            raise DocumentRevisionConflict(
                f"A revisão do documento mudou para {document['revision']}; recarregue antes de vincular."
            )
        if document["role"] is None:
            raise InvalidDocumentGroup(
                "Confirme a classificação como fatura, boleto ou comprovante de pagamento antes de vincular"
            )
        return document

    def _insert_member(
        self,
        connection: Any,
        group_id: str,
        document: dict[str, Any],
        now: str,
    ) -> None:
        from psycopg.types.json import Jsonb

        connection.execute(
            """INSERT INTO docstore.document_group_members
               (owner_id,id,group_id,document_id,role,link_kind,evidence_json,added_at)
               VALUES (%s,%s,%s,%s,%s,'confirmed',%s,%s)""",
            (
                self._owner_id,
                str(uuid4()),
                group_id,
                document["id"],
                document["role"],
                Jsonb(
                    {
                        "human_confirmed": True,
                        "document_revision": document["revision"],
                    }
                ),
                now,
            ),
        )

    def _record_event(
        self,
        connection: Any,
        group_id: str,
        event_type: str,
        before_revision: int,
        after_revision: int,
        metadata: dict[str, Any],
        now: str,
    ) -> None:
        from psycopg.types.json import Jsonb

        connection.execute(
            """INSERT INTO docstore.audit_events
               (owner_id,id,entity_type,entity_id,event_type,before_revision,
                after_revision,metadata_json,created_at,actor)
               VALUES (%s,%s,'document_group',%s,%s,%s,%s,%s,%s,'authenticated_user')""",
            (
                self._owner_id,
                str(uuid4()),
                group_id,
                event_type,
                before_revision,
                after_revision,
                Jsonb(metadata),
                now,
            ),
        )

    def _group_for_document(self, document_id: str, group_id: str) -> dict[str, Any]:
        from .document_reads import PostgresDocumentReadRepository

        groups = PostgresDocumentReadRepository(
            self._database, self._owner_id
        ).groups_for_document(document_id)
        for group in groups:
            if group["id"] == group_id:
                return group
        raise DocumentGroupConflict("A cobrança foi alterada; recarregue os documentos")


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        decoded = json.loads(value)
        return decoded if isinstance(decoded, dict) else {}
    return {}


def _raise_group_unique_conflict(error: Exception) -> None:
    if getattr(error, "sqlstate", None) == "23505":
        raise DocumentGroupConflict(
            "Um dos documentos já está vinculado a outra cobrança"
        ) from error


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


__all__ = ["PostgresDocumentGroupRepository"]
