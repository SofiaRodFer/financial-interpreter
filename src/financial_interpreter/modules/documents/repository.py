"""Persistência do acervo documental em tabelas próprias do subsistema."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from ...connectors.extraction.local_documents import (
    EXTRACTOR_ID,
    EXTRACTOR_VERSION,
    ExtractionResult,
    suggested_values,
)
from ...infrastructure.database import DocumentsDatabase
from ...infrastructure.file_store import StoredBlob


class DocumentSchemaUnavailable(RuntimeError):
    """O comando explícito de inicialização documental ainda não foi executado."""


class DocumentNotFound(LookupError):
    """O documento solicitado não existe no acervo local."""


class DocumentRevisionConflict(RuntimeError):
    """A revisão mudou desde que o cliente leu o documento."""


class DocumentGroupConflict(RuntimeError):
    """Um documento já pertence a outro grupo ou os vínculos se contradizem."""


class DocumentGroupRevisionConflict(RuntimeError):
    """O grupo mudou desde que o cliente o leu."""


class InvalidDocumentGroup(ValueError):
    """Os documentos não podem compor o vínculo solicitado."""


class DocumentRepository:
    def __init__(self, database: DocumentsDatabase) -> None:
        self.database = database

    def is_ready(self) -> bool:
        if not self.database.path.is_file():
            return False
        try:
            with closing(
                sqlite3.connect(f"{self.database.path.as_uri()}?mode=ro", uri=True)
            ) as connection:
                row = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_blobs'"
                ).fetchone()
            return row is not None
        except sqlite3.Error:
            return False

    def is_grouping_ready(self) -> bool:
        if not self.database.path.is_file():
            return False
        try:
            with closing(
                sqlite3.connect(f"{self.database.path.as_uri()}?mode=ro", uri=True)
            ) as connection:
                row = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_groups'"
                ).fetchone()
            return row is not None
        except sqlite3.Error:
            return False

    def _require_schema(self, connection: sqlite3.Connection) -> None:
        ready = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_blobs'"
        ).fetchone()
        if ready is None:
            raise DocumentSchemaUnavailable(
                "O schema documental ainda não foi inicializado"
            )

    def target_matches_category(self, target_id: str, category: str) -> bool:
        """Confirma que um destino ativo existe e corresponde à categoria."""
        try:
            with closing(self.database.connect()) as connection:
                row = connection.execute(
                    "SELECT 1 FROM document_targets WHERE id=? AND category=? AND active=1",
                    (target_id, category),
                ).fetchone()
            return row is not None
        except sqlite3.OperationalError:
            return False

    def record_upload(
        self,
        blob: StoredBlob,
        original_name: str,
        extraction: ExtractionResult,
    ) -> dict[str, Any]:
        moment = datetime.now(UTC).isoformat(timespec="seconds")
        document_id = str(uuid4())
        blob_id = str(uuid4())
        source_id = str(uuid4())
        extraction_id = str(uuid4())
        # A repetição do mesmo arquivo pelo mesmo perfil é a mesma origem.
        # Outras fontes (ex.: uma futura integração) terão chaves próprias.
        source_key = f"local-profile:upload:{blob.sha256}"
        values, field_origins = suggested_values(extraction)

        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                existing_blob = connection.execute(
                    "SELECT id FROM document_blobs WHERE sha256=?", (blob.sha256,)
                ).fetchone()
                if existing_blob:
                    blob_id = str(existing_blob["id"])
                else:
                    connection.execute(
                        """INSERT INTO document_blobs
                        (id,sha256,size_bytes,detected_mime,storage_key,created_at)
                        VALUES(?,?,?,?,?,?)""",
                        (
                            blob_id,
                            blob.sha256,
                            blob.size_bytes,
                            blob.detected_mime,
                            blob.storage_key,
                            moment,
                        ),
                    )

                existing_document = connection.execute(
                    "SELECT id FROM documents WHERE blob_id=?", (blob_id,)
                ).fetchone()
                duplicate = existing_document is not None
                if duplicate:
                    document_id = str(existing_document["id"])
                else:
                    connection.execute(
                        """INSERT INTO documents
                        (id,blob_id,primary_original_name,current_revision,ingest_state,
                         extraction_state,created_at,updated_at)
                        VALUES(?,?,?,1,'stored',?,?,?)""",
                        (
                            document_id,
                            blob_id,
                            original_name,
                            extraction.status,
                            moment,
                            moment,
                        ),
                    )
                    connection.execute(
                        """INSERT INTO document_revisions
                        (document_id,revision,values_json,field_origins_json,actor,reason,created_at)
                        VALUES(?,1,?,?, 'local_ingest','Leitura local inicial',?)""",
                        (
                            document_id,
                            json.dumps(values, ensure_ascii=False, sort_keys=True),
                            json.dumps(
                                field_origins, ensure_ascii=False, sort_keys=True
                            ),
                            moment,
                        ),
                    )
                    connection.execute(
                        """INSERT INTO document_extractions
                        (id,document_id,extractor_id,extractor_version,input_sha256,status,
                         output_json,started_at,finished_at,error_code)
                        VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (
                            extraction_id,
                            document_id,
                            EXTRACTOR_ID,
                            EXTRACTOR_VERSION,
                            blob.sha256,
                            extraction.status,
                            extraction.as_json(),
                            moment,
                            moment,
                            extraction.error_code,
                        ),
                    )

                source_exists = connection.execute(
                    "SELECT 1 FROM document_sources WHERE source_kind='local_upload' AND external_key=?",
                    (source_key,),
                ).fetchone()
                if source_exists is None:
                    connection.execute(
                        """INSERT INTO document_sources
                        (id,document_id,source_kind,external_key,original_name,received_at,provider_metadata_json)
                        VALUES(?,?,'local_upload',?,?,?,'{}')""",
                        (source_id, document_id, source_key, original_name, moment),
                    )
                    connection.execute(
                        """INSERT INTO audit_events
                        (id,entity_type,entity_id,event_type,after_revision,metadata_json,created_at,actor)
                        VALUES(?, 'document', ?, ?, ?, ?, ?, 'local_user')""",
                        (
                            str(uuid4()),
                            document_id,
                            "source_added_duplicate"
                            if duplicate
                            else "document_ingested",
                            None if duplicate else 1,
                            json.dumps(
                                {"source_kind": "local_upload", "sha256": blob.sha256}
                            ),
                            moment,
                        ),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        document = self.get(document_id)
        if document is None:
            raise DocumentNotFound("O documento recém-gravado não foi localizado")
        document["duplicate"] = duplicate
        return document

    def list(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            rows = connection.execute(
                """SELECT d.id,d.primary_original_name,d.current_revision,d.ingest_state,
                          d.extraction_state,d.created_at,d.updated_at,b.detected_mime,
                          b.size_bytes,b.sha256,r.values_json,r.field_origins_json,
                          (SELECT COUNT(*) FROM document_sources s WHERE s.document_id=d.id) source_count
                   FROM documents d JOIN document_blobs b ON b.id=d.blob_id
                   LEFT JOIN document_revisions r
                     ON r.document_id=d.id AND r.revision=d.current_revision
                   ORDER BY d.updated_at DESC,d.id LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
        return [self._serialize(row) for row in rows]

    def summary(self) -> dict[str, int]:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            rows = connection.execute(
                """SELECT r.values_json FROM documents d
                   JOIN document_revisions r
                     ON r.document_id=d.id AND r.revision=d.current_revision"""
            ).fetchall()
        pending = sum(
            1
            for row in rows
            if not json.loads(row["values_json"]).get("confirmed", False)
        )
        return {"total": len(rows), "pending": pending}

    def get(self, document_id: str) -> dict[str, Any] | None:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            row = connection.execute(
                """SELECT d.id,d.primary_original_name,d.current_revision,d.ingest_state,
                          d.extraction_state,d.created_at,d.updated_at,b.detected_mime,
                          b.size_bytes,b.sha256,b.storage_key,r.values_json,r.field_origins_json,
                          (SELECT COUNT(*) FROM document_sources s WHERE s.document_id=d.id) source_count,
                          (SELECT e.output_json FROM document_extractions e
                           WHERE e.document_id=d.id ORDER BY e.started_at DESC,e.id DESC LIMIT 1) extraction_json,
                          (SELECT dd.id FROM document_decisions dd
                           WHERE dd.document_id=d.id AND dd.document_revision=d.current_revision
                           ORDER BY dd.created_at DESC,dd.id DESC LIMIT 1) decision_id,
                          (SELECT dd.result_json FROM document_decisions dd
                           WHERE dd.document_id=d.id AND dd.document_revision=d.current_revision
                           ORDER BY dd.created_at DESC,dd.id DESC LIMIT 1) decision_result_json,
                          (SELECT da.approval_kind FROM document_decisions dd
                           JOIN document_approvals da ON da.decision_id=dd.id
                           WHERE dd.document_id=d.id AND dd.document_revision=d.current_revision
                           ORDER BY dd.created_at DESC,dd.id DESC LIMIT 1) approval_kind
                   FROM documents d JOIN document_blobs b ON b.id=d.blob_id
                   LEFT JOIN document_revisions r
                     ON r.document_id=d.id AND r.revision=d.current_revision
                   WHERE d.id=?""",
                (document_id,),
            ).fetchone()
        if row is None:
            return None
        item = self._serialize(row)
        item["storage_key"] = row["storage_key"]
        output = json.loads(row["extraction_json"] or "{}")
        item["extracted_fields"] = output.get("fields", [])
        item["decision"] = (
            {
                "id": row["decision_id"],
                "result": json.loads(row["decision_result_json"]),
                "approval_kind": row["approval_kind"],
            }
            if row["decision_id"]
            else None
        )
        item["bill_payment_groups"] = self.groups_for_document(document_id)
        return item

    def groups_for_document(self, document_id: str) -> list[dict[str, Any]]:
        """Retorna somente vínculos ativos, com classificação atual de cada membro."""
        if not self.is_grouping_ready():
            return []
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            rows = connection.execute(
                """SELECT g.id group_id,g.revision group_revision,g.account_id,g.competence,
                          g.status,m.document_id,m.role,m.added_at,d.primary_original_name,
                          d.current_revision,r.values_json
                   FROM document_group_members mine
                   JOIN document_groups g ON g.id=mine.group_id
                   JOIN document_group_members m ON m.group_id=g.id AND m.removed_at IS NULL
                   JOIN documents d ON d.id=m.document_id
                   JOIN document_revisions r
                     ON r.document_id=d.id AND r.revision=d.current_revision
                   WHERE mine.document_id=? AND mine.removed_at IS NULL AND g.status='active'
                   ORDER BY g.created_at,g.id,m.added_at,m.id""",
                (document_id,),
            ).fetchall()
        groups: dict[str, dict[str, Any]] = {}
        for row in rows:
            group_id = str(row["group_id"])
            group = groups.setdefault(
                group_id,
                {
                    "id": group_id,
                    "revision": int(row["group_revision"]),
                    "kind": "bill_payment",
                    "account_id": row["account_id"],
                    "competence": row["competence"],
                    "status": row["status"],
                    "members": [],
                },
            )
            values = json.loads(row["values_json"] or "{}")
            group["members"].append(
                {
                    "document_id": row["document_id"],
                    "name": row["primary_original_name"],
                    "revision": int(row["current_revision"]),
                    "role": row["role"],
                    "document_type": values.get("document_type", "unknown"),
                    "target_id": values.get("target_id", ""),
                    "target_name": values.get("target_name", ""),
                    "competence": values.get("competence", ""),
                }
            )
        return list(groups.values())

    def create_bill_payment_group(
        self,
        primary_document_id: str,
        related_document_id: str,
        *,
        expected_primary_revision: int,
        expected_related_revision: int,
    ) -> dict[str, Any]:
        """Cria grupo somente após confirmação explícita entre fatura e comprovante."""
        if primary_document_id == related_document_id:
            raise InvalidDocumentGroup("Escolha dois documentos diferentes")
        now = datetime.now(UTC).isoformat(timespec="seconds")
        group_id = str(uuid4())
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_group_schema(connection)
                primary = self._current_group_document(
                    connection, primary_document_id, expected_primary_revision
                )
                related = self._current_group_document(
                    connection, related_document_id, expected_related_revision
                )
                primary_role = _bill_payment_role(primary["values"])
                related_role = _bill_payment_role(related["values"])
                if {primary_role, related_role} != {"bill", "payment_receipt"}:
                    raise InvalidDocumentGroup(
                        "Vincule uma fatura ou boleto a um comprovante de pagamento"
                    )
                self._validate_group_classifications(primary, related)
                occupied = connection.execute(
                    """SELECT document_id FROM document_group_members
                       WHERE document_id IN (?,?) AND removed_at IS NULL""",
                    (primary_document_id, related_document_id),
                ).fetchall()
                if occupied:
                    raise DocumentGroupConflict(
                        "Um dos documentos já está vinculado a outra cobrança"
                    )
                bill = primary if primary_role == "bill" else related
                connection.execute(
                    """INSERT INTO document_groups
                       (id,group_kind,account_id,competence,revision,status,created_at,updated_at)
                       VALUES(?,'bill_payment',?,?,1,'active',?,?)""",
                    (
                        group_id,
                        bill["values"].get("target_id") or None,
                        bill["values"].get("competence") or None,
                        now,
                        now,
                    ),
                )
                for document, role in ((primary, primary_role), (related, related_role)):
                    self._insert_group_member(
                        connection, group_id, document, role, now
                    )
                self._record_group_event(
                    connection,
                    group_id,
                    "bill_payment_group_created",
                    0,
                    1,
                    {"document_ids": [primary_document_id, related_document_id]},
                    now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return next(group for group in self.groups_for_document(primary_document_id) if group["id"] == group_id)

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
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_group_schema(connection)
                group = connection.execute(
                    "SELECT revision,account_id,competence,status FROM document_groups WHERE id=?",
                    (group_id,),
                ).fetchone()
                if group is None or group["status"] != "active":
                    raise DocumentGroupConflict("A cobrança não está mais ativa")
                current_group_revision = int(group["revision"])
                if current_group_revision != expected_group_revision:
                    raise DocumentGroupRevisionConflict(
                        f"A cobrança mudou para a revisão {current_group_revision}; recarregue os documentos."
                    )
                anchor = self._current_group_document(
                    connection, anchor_document_id, expected_anchor_revision
                )
                related = self._current_group_document(
                    connection, related_document_id, expected_related_revision
                )
                anchor_member = connection.execute(
                    """SELECT role FROM document_group_members
                       WHERE group_id=? AND document_id=? AND removed_at IS NULL""",
                    (group_id, anchor_document_id),
                ).fetchone()
                if anchor_member is None:
                    raise DocumentGroupConflict(
                        "O documento selecionado não pertence mais a esta cobrança"
                    )
                role = _bill_payment_role(related["values"])
                if not _bill_payment_role(anchor["values"]):
                    raise InvalidDocumentGroup("A classificação do documento principal não permite vínculo")
                group_metadata = dict(group)
                self._validate_group_metadata(group_metadata, anchor)
                self._validate_group_metadata(group_metadata, related)
                has_active_bill = connection.execute(
                    """SELECT 1 FROM document_group_members
                       WHERE group_id=? AND role='bill' AND removed_at IS NULL""",
                    (group_id,),
                ).fetchone() is not None
                if role == "payment_receipt" and not has_active_bill:
                    raise InvalidDocumentGroup(
                        "Vincule uma fatura ou boleto antes de adicionar outros comprovantes"
                    )
                if role == "bill":
                    existing_bill = connection.execute(
                        """SELECT 1 FROM document_group_members
                           WHERE group_id=? AND role='bill' AND removed_at IS NULL""",
                        (group_id,),
                    ).fetchone()
                    if existing_bill:
                        raise InvalidDocumentGroup(
                            "Esta cobrança já tem uma fatura ou boleto; anexe outro comprovante"
                        )
                occupied = connection.execute(
                    "SELECT group_id FROM document_group_members WHERE document_id=? AND removed_at IS NULL",
                    (related_document_id,),
                ).fetchone()
                if occupied:
                    raise DocumentGroupConflict(
                        "O documento já está vinculado a outra cobrança"
                    )
                self._insert_group_member(connection, group_id, related, role, now)
                revision = current_group_revision + 1
                bill_values = (
                    related["values"] if role == "bill" else anchor["values"]
                )
                connection.execute(
                    """UPDATE document_groups
                       SET account_id=COALESCE(account_id,?),
                           competence=COALESCE(competence,?),revision=?,updated_at=? WHERE id=?""",
                    (
                        bill_values.get("target_id") or None,
                        bill_values.get("competence") or None,
                        revision,
                        now,
                        group_id,
                    ),
                )
                self._record_group_event(
                    connection,
                    group_id,
                    "bill_payment_member_added",
                    current_group_revision,
                    revision,
                    {"document_id": related_document_id, "role": role},
                    now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return next(group for group in self.groups_for_document(anchor_document_id) if group["id"] == group_id)

    def remove_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_group_revision: int,
    ) -> dict[str, Any]:
        if anchor_document_id == related_document_id:
            raise InvalidDocumentGroup("O documento principal não pode ser removido por esta ação")
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_group_schema(connection)
                group = connection.execute(
                    "SELECT revision,status FROM document_groups WHERE id=?", (group_id,)
                ).fetchone()
                if group is None or group["status"] != "active":
                    raise DocumentGroupConflict("A cobrança não está mais ativa")
                current_revision = int(group["revision"])
                if current_revision != expected_group_revision:
                    raise DocumentGroupRevisionConflict(
                        f"A cobrança mudou para a revisão {current_revision}; recarregue os documentos."
                    )
                anchor = connection.execute(
                    """SELECT 1 FROM document_group_members
                       WHERE group_id=? AND document_id=? AND removed_at IS NULL""",
                    (group_id, anchor_document_id),
                ).fetchone()
                related = connection.execute(
                    """SELECT role FROM document_group_members
                       WHERE group_id=? AND document_id=? AND removed_at IS NULL""",
                    (group_id, related_document_id),
                ).fetchone()
                if anchor is None or related is None:
                    raise DocumentGroupConflict("O vínculo já foi alterado ou removido")
                connection.execute(
                    """UPDATE document_group_members SET removed_at=?
                       WHERE group_id=? AND document_id=? AND removed_at IS NULL""",
                    (now, group_id, related_document_id),
                )
                revision = current_revision + 1
                connection.execute(
                    "UPDATE document_groups SET revision=?,updated_at=? WHERE id=?",
                    (revision, now, group_id),
                )
                self._record_group_event(
                    connection,
                    group_id,
                    "bill_payment_member_removed",
                    current_revision,
                    revision,
                    {"document_id": related_document_id, "role": related["role"]},
                    now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return next(group for group in self.groups_for_document(anchor_document_id) if group["id"] == group_id)

    def _require_group_schema(self, connection: sqlite3.Connection) -> None:
        self._require_schema(connection)
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_groups'"
        ).fetchone()
        if exists is None:
            raise DocumentSchemaUnavailable(
                "Atualize o acervo com financial-interpreter init-documents para habilitar vínculos"
            )

    @staticmethod
    def _current_group_document(
        connection: sqlite3.Connection, document_id: str, expected_revision: int
    ) -> dict[str, Any]:
        row = connection.execute(
            """SELECT d.current_revision,r.values_json FROM documents d
               JOIN document_revisions r
                 ON r.document_id=d.id AND r.revision=d.current_revision WHERE d.id=?""",
            (document_id,),
        ).fetchone()
        if row is None:
            raise DocumentNotFound(document_id)
        revision = int(row["current_revision"])
        if revision != expected_revision:
            raise DocumentRevisionConflict(
                f"A revisão do documento mudou para {revision}; recarregue antes de vincular."
            )
        values = json.loads(row["values_json"] or "{}")
        role = _bill_payment_role(values)
        if role is None:
            raise InvalidDocumentGroup(
                "Confirme a classificação como fatura, boleto ou comprovante de pagamento antes de vincular"
            )
        return {"id": document_id, "revision": revision, "values": values, "role": role}

    @staticmethod
    def _validate_group_classifications(
        primary: dict[str, Any], related: dict[str, Any]
    ) -> None:
        if primary["role"] == related["role"]:
            raise InvalidDocumentGroup("O grupo precisa de uma fatura ou boleto e um comprovante")
        DocumentRepository._validate_group_metadata({}, primary)
        DocumentRepository._validate_group_metadata({}, related)
        bill = primary if primary["role"] == "bill" else related
        receipt = related if bill is primary else primary
        bill_target = bill["values"].get("target_id") or ""
        receipt_target = receipt["values"].get("target_id") or ""
        bill_period = bill["values"].get("competence") or ""
        receipt_period = receipt["values"].get("competence") or ""
        if bill_target and receipt_target and bill_target != receipt_target:
            raise InvalidDocumentGroup("A conta recorrente dos documentos é diferente")
        if bill_period and receipt_period and bill_period != receipt_period:
            raise InvalidDocumentGroup("A competência dos documentos é diferente")

    @staticmethod
    def _validate_group_metadata(group: dict[str, Any], document: dict[str, Any]) -> None:
        values = document["values"]
        if not values.get("confirmed") or values.get("category") != "Contas":
            raise InvalidDocumentGroup("Confirme os dois documentos na categoria Contas antes de vinculá-los")
        target_id = values.get("target_id") or None
        competence = values.get("competence") or None
        group_account = group.get("account_id")
        group_competence = group.get("competence")
        if group_account and target_id and group_account != target_id:
            raise InvalidDocumentGroup("A conta recorrente é diferente da desta cobrança")
        if group_competence and competence and group_competence != competence:
            raise InvalidDocumentGroup("A competência é diferente da desta cobrança")

    @staticmethod
    def _insert_group_member(
        connection: sqlite3.Connection,
        group_id: str,
        document: dict[str, Any],
        role: str,
        now: str,
    ) -> None:
        connection.execute(
            """INSERT INTO document_group_members
               (id,group_id,document_id,role,link_kind,evidence_json,added_at)
               VALUES(?,?,?,?,'confirmed',?,?)""",
            (
                str(uuid4()),
                group_id,
                document["id"],
                role,
                json.dumps(
                    {"human_confirmed": True, "document_revision": document["revision"]},
                    sort_keys=True,
                ),
                now,
            ),
        )

    @staticmethod
    def _record_group_event(
        connection: sqlite3.Connection,
        group_id: str,
        event_type: str,
        before_revision: int,
        after_revision: int,
        metadata: dict[str, Any],
        now: str,
    ) -> None:
        connection.execute(
            """INSERT INTO audit_events
               (id,entity_type,entity_id,event_type,before_revision,after_revision,
                metadata_json,created_at,actor)
               VALUES(?,'document_group',?,?,?,?,?,?,'local_user')""",
            (
                str(uuid4()),
                group_id,
                event_type,
                before_revision,
                after_revision,
                json.dumps(metadata, ensure_ascii=False, sort_keys=True),
                now,
            ),
        )

    def update_classification(
        self,
        document_id: str,
        expected_revision: int,
        payload: dict[str, str],
        rule_suggestion: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        category = payload["category"]
        values = {
            "document_type": payload["document_type"],
            "category": category,
            "target_name": payload["target_name"].strip(),
            "target_id": payload.get("target_id", "").strip(),
            "competence": payload["period"].strip() if category == "Contas" else "",
            "organization_period": payload["period"].strip()
            if category != "Contas"
            else "",
            "amount": _normalize_amount(payload["amount"]),
            "confirmed": True,
        }
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                row = connection.execute(
                    """SELECT d.current_revision,r.values_json,r.field_origins_json
                       FROM documents d JOIN document_revisions r
                         ON r.document_id=d.id AND r.revision=d.current_revision WHERE d.id=?""",
                    (document_id,),
                ).fetchone()
                if row is None:
                    raise DocumentNotFound(document_id)
                current_revision = int(row["current_revision"])
                if current_revision != expected_revision:
                    raise DocumentRevisionConflict(
                        f"A revisão atual é {current_revision}; recarregue o documento antes de salvar."
                    )
                revision = current_revision + 1
                old_values = json.loads(row["values_json"])
                old_origins = json.loads(row["field_origins_json"])
                updated_values = {**old_values, **values}
                group_schema = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_group_members'"
                ).fetchone()
                if group_schema:
                    membership = connection.execute(
                        """SELECT role FROM document_group_members
                           WHERE document_id=? AND removed_at IS NULL""",
                        (document_id,),
                    ).fetchone()
                    if membership is not None and (
                        _bill_payment_role(updated_values) != membership["role"]
                        or updated_values.get("category") != "Contas"
                        or old_values.get("target_id", "") != updated_values.get("target_id", "")
                        or old_values.get("competence", "") != updated_values.get("competence", "")
                    ):
                        raise InvalidDocumentGroup(
                            "Desvincule o documento da cobrança antes de alterar tipo, conta ou competência"
                        )
                changed_fields = list(values)
                updated_origins = dict(old_origins)
                for field_name in changed_fields:
                    updated_origins[field_name] = {
                        "method": "manual",
                        "quality": "validated",
                        "evidence": None,
                        "confirmed": True,
                    }
                connection.execute(
                    """INSERT INTO document_revisions
                    (document_id,revision,values_json,field_origins_json,actor,reason,created_at)
                    VALUES(?,?,?,?, 'local_user','Revisão manual',?)""",
                    (
                        document_id,
                        revision,
                        json.dumps(updated_values, ensure_ascii=False, sort_keys=True),
                        json.dumps(updated_origins, ensure_ascii=False, sort_keys=True),
                        now,
                    ),
                )
                connection.execute(
                    "UPDATE documents SET current_revision=?,updated_at=? WHERE id=?",
                    (revision, now, document_id),
                )
                decision_id = str(uuid4())
                suggestion = rule_suggestion or {}
                selected = suggestion.get("selected") if isinstance(suggestion, dict) else None
                reviewed_period = (
                    updated_values["competence"]
                    if category == "Contas"
                    else updated_values["organization_period"]
                )
                suggestion_applied = bool(
                    isinstance(selected, dict)
                    and selected.get("target_id") == updated_values.get("target_id")
                    and selected.get("category") == updated_values.get("category")
                    and selected.get("document_type") == updated_values.get("document_type")
                    and (selected.get("period") or "") == reviewed_period
                )
                selected_summary = None
                if isinstance(selected, dict):
                    selected_summary = {
                        key: selected.get(key)
                        for key in (
                            "category", "document_type", "target_id", "period",
                            "period_field", "destination_preview", "rule_ids",
                            "rule_versions", "strong_identity",
                        )
                    }
                suggestion_summary = (
                    {
                        "status": suggestion.get("status"),
                        "ruleset_hash": suggestion.get("ruleset_hash"),
                        "candidates": [
                            {
                                key: candidate.get(key)
                                for key in ("rule_id", "rule_name", "rule_version", "decision")
                            }
                            for candidate in suggestion.get("candidates", [])
                            if isinstance(candidate, dict)
                        ],
                        "selected": selected_summary,
                        "requires_human_confirmation": True,
                        "automatic_archive": False,
                    }
                    if suggestion
                    else None
                )
                decision_result = {
                    "classification_revision": revision,
                    "rule_suggestion": suggestion_summary,
                    "suggestion_applied": suggestion_applied,
                }
                ruleset_hash = str(
                    suggestion.get("ruleset_hash") or hashlib.sha256(b"[]").hexdigest()
                )
                extraction_row = connection.execute(
                    """SELECT id FROM document_extractions WHERE document_id=?
                       ORDER BY started_at DESC,id DESC LIMIT 1""",
                    (document_id,),
                ).fetchone()
                connection.execute(
                    """INSERT INTO document_decisions
                    (id,document_id,document_revision,decision_kind,result_json,ruleset_hash,
                     extraction_ids_json,created_at)
                    VALUES(?,?,?,'classification',?,?,?,?)""",
                    (
                        decision_id,
                        document_id,
                        revision,
                        json.dumps(decision_result, ensure_ascii=False, sort_keys=True),
                        ruleset_hash,
                        json.dumps([extraction_row["id"]] if extraction_row else []),
                        now,
                    ),
                )
                connection.execute(
                    """INSERT INTO document_approvals
                    (id,decision_id,approval_kind,approved_at,actor)
                    VALUES(?,?,'human',?,'local_user')""",
                    (str(uuid4()), decision_id, now),
                )
                connection.execute(
                    """INSERT INTO audit_events
                    (id,entity_type,entity_id,event_type,before_revision,after_revision,
                     metadata_json,created_at,actor)
                    VALUES(?, 'document', ?, 'classification_revised', ?, ?, ?, ?, 'local_user')""",
                    (
                        str(uuid4()),
                        document_id,
                        revision - 1,
                        revision,
                        json.dumps(
                            {"fields": changed_fields, "decision_id": decision_id},
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        updated = self.get(document_id)
        if updated is None:
            raise DocumentNotFound(document_id)
        return updated

    @staticmethod
    def _serialize(row: sqlite3.Row) -> dict[str, Any]:
        values = json.loads(row["values_json"] or "{}")
        origins = json.loads(row["field_origins_json"] or "{}")
        category = values.get("category") or "Outros"
        period = (
            values.get("competence")
            if category == "Contas"
            else values.get("organization_period")
        )
        return {
            "id": row["id"],
            "name": row["primary_original_name"],
            "mime_type": row["detected_mime"],
            "size_bytes": row["size_bytes"],
            "sha256": row["sha256"],
            "revision": row["current_revision"],
            "ingest_state": row["ingest_state"],
            "extraction_state": row["extraction_state"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "source_count": row["source_count"],
            "classification": {
                **values,
                "period": period or "",
            },
            "field_origins": origins,
        }


def _normalize_amount(raw: str) -> str:
    value = raw.strip().replace("R$", "").replace(" ", "")
    if not value:
        return ""
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    integer_part = value.split(".", 1)[0].lstrip("0")
    if len(integer_part) > 18 or not re.fullmatch(r"\d+(?:\.\d{1,2})?", value):
        raise ValueError("Informe um valor monetário com até duas casas decimais")
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("Informe um valor monetário válido") from error
    if not amount.is_finite() or amount < 0 or amount.as_tuple().exponent < -2:
        raise ValueError("O valor precisa ser positivo ou zero")
    return f"{amount.quantize(Decimal('0.01')):.2f}"


def _bill_payment_role(values: dict[str, Any]) -> str | None:
    document_type = values.get("document_type")
    if document_type in {"bill", "bank_slip"}:
        return "bill"
    if document_type == "payment_receipt":
        return "payment_receipt"
    return None


__all__ = [
    "DocumentGroupConflict",
    "DocumentGroupRevisionConflict",
    "DocumentNotFound",
    "DocumentRepository",
    "DocumentRevisionConflict",
    "DocumentSchemaUnavailable",
    "InvalidDocumentGroup",
]
