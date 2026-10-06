"""Catálogo documental e ciclo local de rascunho, teste e publicação de regras."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ...connectors.extraction.labeled_text import (
    extract_labeled_fields,
    validate_label_profile,
)
from ...infrastructure.database import DocumentsDatabase
from .rule_engine import (
    canonical_json,
    content_hash,
    evaluate_rule,
    is_strong_identity_group,
    normalize_field_value,
    validate_rule,
)
from .service import DocumentFileUnavailable, DocumentNotFound


class RulesSchemaUnavailable(RuntimeError):
    """As tabelas de contas e regras ainda não foram inicializadas."""


class RuleNotFound(LookupError):
    """Conta, assunto ou regra não encontrada."""


class RuleRevisionConflict(RuntimeError):
    """O rascunho mudou desde que a tela foi aberta."""


class RuleTestConflict(RuntimeError):
    """O teste não corresponde mais ao rascunho/extratores atuais."""


class RuleService:
    def __init__(self, database: DocumentsDatabase, document_service: Any | None = None) -> None:
        self.database = database
        self.document_service = document_service

    def is_ready(self) -> bool:
        if not self.database.path.is_file():
            return False
        try:
            with closing(sqlite3.connect(f"{self.database.path.as_uri()}?mode=ro", uri=True)) as connection:
                return connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_rule_versions'"
                ).fetchone() is not None
        except sqlite3.Error:
            return False

    def _require_schema(self, connection: sqlite3.Connection) -> None:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_rule_versions'"
        ).fetchone()
        if row is None:
            raise RulesSchemaUnavailable(
                "O cadastro e as regras ainda não foram inicializados. Feche o app e execute financial-interpreter init-documents."
            )

    def list_targets(self, kind: str) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            rows = connection.execute(
                """SELECT t.id,t.target_kind,t.name,t.category,t.active,t.revision,
                          d.folder_label,d.version AS destination_version,d.period_layout
                   FROM document_targets t
                   LEFT JOIN document_target_destinations d
                     ON d.target_id=t.id AND d.is_current=1
                   WHERE t.target_kind=? ORDER BY t.active DESC,t.name COLLATE NOCASE,t.id""",
                (kind,),
            ).fetchall()
        return [self._target_json(row) for row in rows]

    def create_target(
        self, kind: str, name: str, folder_label: str, category: str,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]:
        self._validate_target(kind, name, folder_label, category)
        now = _now()
        target_id = str(uuid4())
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                self._check_destination_collision(
                    connection, category, folder_label.strip(), allow_shared_destination
                )
                connection.execute(
                    """INSERT INTO document_targets
                       (id,target_kind,name,category,active,revision,created_at,updated_at)
                       VALUES(?,?,?,?,1,1,?,?)""",
                    (target_id, kind, name.strip(), category, now, now),
                )
                connection.execute(
                    """INSERT INTO document_target_destinations
                       (id,target_id,version,folder_label,period_layout,is_current,created_at)
                       VALUES(?,?,1,?,'YYYY/MM',1,?)""",
                    (str(uuid4()), target_id, folder_label.strip(), now),
                )
                connection.commit()
            except sqlite3.IntegrityError as error:
                connection.rollback()
                raise ValueError("Já existe um cadastro com esse nome") from error
            except Exception:
                connection.rollback()
                raise
        return next(item for item in self.list_targets(kind) if item["id"] == target_id)

    def update_target(
        self,
        target_id: str,
        *,
        kind: str,
        expected_revision: int,
        name: str,
        folder_label: str,
        category: str,
        active: bool,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]:
        self._validate_target(kind, name, folder_label, category)
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                row = connection.execute(
                    """SELECT t.revision,t.category,d.version,d.folder_label FROM document_targets t
                       LEFT JOIN document_target_destinations d
                         ON d.target_id=t.id AND d.is_current=1
                       WHERE t.id=? AND t.target_kind=?""",
                    (target_id, kind),
                ).fetchone()
                if row is None:
                    raise RuleNotFound(target_id)
                current_revision = int(row["revision"])
                if current_revision != expected_revision:
                    raise RuleRevisionConflict(
                        f"A revisão atual é {current_revision}; recarregue o cadastro antes de salvar."
                    )
                old_folder = str(row["folder_label"] or "")
                if old_folder != folder_label.strip() or str(row["category"]) != category:
                    self._check_destination_collision(
                        connection, category, folder_label.strip(), allow_shared_destination,
                        except_target_id=target_id,
                    )
                    connection.execute(
                        "UPDATE document_target_destinations SET is_current=0 WHERE target_id=? AND is_current=1",
                        (target_id,),
                    )
                    connection.execute(
                        """INSERT INTO document_target_destinations
                           (id,target_id,version,folder_label,period_layout,is_current,created_at)
                           VALUES(?,?,?,?,'YYYY/MM',1,?)""",
                        (
                            str(uuid4()), target_id, int(row["version"] or 0) + 1,
                            folder_label.strip(), now,
                        ),
                    )
                connection.execute(
                    """UPDATE document_targets SET name=?,category=?,active=?,revision=revision+1,
                       updated_at=? WHERE id=?""",
                    (name.strip(), category, 1 if active else 0, now, target_id),
                )
                connection.commit()
            except sqlite3.IntegrityError as error:
                connection.rollback()
                raise ValueError("Já existe um cadastro com esse nome") from error
            except Exception:
                connection.rollback()
                raise
        return next(item for item in self.list_targets(kind) if item["id"] == target_id)

    def get_label_profile(self, target_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            self._require_label_profile_schema(connection)
            if connection.execute("SELECT 1 FROM document_targets WHERE id=?", (target_id,)).fetchone() is None:
                raise RuleNotFound(target_id)
            row = connection.execute(
                """SELECT p.target_id,p.revision,p.current_version,p.enabled,p.draft_json,p.draft_hash,
                          v.profile_json AS published_json,v.profile_hash AS published_hash
                   FROM document_label_profiles p LEFT JOIN document_label_profile_versions v
                     ON v.target_id=p.target_id AND v.version=p.current_version
                   WHERE p.target_id=?""",
                (target_id,),
            ).fetchone()
        if row is None:
            return {
                "target_id": target_id, "revision": 0, "current_version": 0,
                "enabled": False, "draft": None, "draft_hash": None,
                "published": None, "published_hash": None,
            }
        return {
            "target_id": row["target_id"], "revision": int(row["revision"]),
            "current_version": int(row["current_version"]), "enabled": bool(row["enabled"]),
            "draft": json.loads(row["draft_json"]), "draft_hash": row["draft_hash"],
            "published": json.loads(row["published_json"]) if row["published_json"] else None,
            "published_hash": row["published_hash"],
        }

    def save_label_profile(
        self, target_id: str, *, expected_revision: int, profile: dict[str, Any]
    ) -> dict[str, Any]:
        normalized = validate_label_profile(profile)
        digest = content_hash(normalized)
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_label_profile_schema(connection)
                target = connection.execute(
                    "SELECT active FROM document_targets WHERE id=?", (target_id,)
                ).fetchone()
                if target is None:
                    raise RuleNotFound(target_id)
                if not target["active"]:
                    raise ValueError("Ative o cadastro antes de configurar um perfil de leitura")
                row = connection.execute(
                    "SELECT revision FROM document_label_profiles WHERE target_id=?", (target_id,)
                ).fetchone()
                if row is None:
                    if expected_revision != 0:
                        raise RuleRevisionConflict("O perfil ainda não existe; recarregue o cadastro")
                    connection.execute(
                        """INSERT INTO document_label_profiles
                           (target_id,revision,current_version,enabled,draft_json,draft_hash,updated_at)
                           VALUES(?,1,0,0,?,?,?)""",
                        (target_id, canonical_json(normalized), digest, now),
                    )
                else:
                    current_revision = int(row["revision"])
                    if current_revision != expected_revision:
                        raise RuleRevisionConflict(
                            f"A revisão atual é {current_revision}; recarregue o perfil antes de salvar."
                        )
                    connection.execute(
                        """UPDATE document_label_profiles SET revision=revision+1,draft_json=?,
                           draft_hash=?,updated_at=? WHERE target_id=?""",
                        (canonical_json(normalized), digest, now, target_id),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_label_profile(target_id)

    def test_label_profile(
        self, target_id: str, *, expected_revision: int, draft_hash: str,
        document_id: str,
    ) -> dict[str, Any]:
        if self.document_service is None:
            raise ValueError("A leitura local do documento não está disponível")
        with closing(self.database.connect()) as connection:
            self._require_label_profile_schema(connection)
            profile_row = connection.execute(
                """SELECT revision,draft_json,draft_hash FROM document_label_profiles
                   WHERE target_id=?""", (target_id,),
            ).fetchone()
        if profile_row is None:
            raise RuleNotFound(target_id)
        if int(profile_row["revision"]) != expected_revision or profile_row["draft_hash"] != draft_hash:
            raise RuleRevisionConflict("O perfil mudou; recarregue e repita o teste")
        profile = validate_label_profile(json.loads(profile_row["draft_json"]))
        source = self.document_service.extract_source_text(document_id)
        extracted = extract_labeled_fields(source["text"], profile)
        passed = all(item["status"] == "found" for item in extracted["diagnostics"])
        fingerprint = _label_profile_fingerprint(source, draft_hash, extracted)
        result = {
            "passed": passed,
            "document_id": document_id,
            "fields": extracted["fields"],
            "diagnostics": extracted["diagnostics"],
            "profile_hash": draft_hash,
            "source_fingerprint": fingerprint,
        }
        persisted_result = {
            "passed": passed,
            "diagnostics": extracted["diagnostics"],
            "profile_hash": draft_hash,
        }
        test_id = str(uuid4())
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_label_profile_schema(connection)
                current = connection.execute(
                    "SELECT revision,draft_hash FROM document_label_profiles WHERE target_id=?",
                    (target_id,),
                ).fetchone()
                if current is None or int(current["revision"]) != expected_revision or current["draft_hash"] != draft_hash:
                    raise RuleRevisionConflict("O perfil mudou durante o teste; execute-o novamente")
                connection.execute(
                    """INSERT INTO document_label_profile_test_runs
                       (id,target_id,profile_revision,draft_hash,document_id,source_fingerprint,
                        passed,result_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (test_id, target_id, expected_revision, draft_hash, document_id,
                     fingerprint, int(passed), canonical_json(persisted_result), now),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {"id": test_id, **result}

    def publish_label_profile(
        self, target_id: str, *, expected_revision: int, test_run_id: str
    ) -> dict[str, Any]:
        if self.document_service is None:
            raise ValueError("A leitura local do documento não está disponível")
        with closing(self.database.connect()) as connection:
            self._require_label_profile_schema(connection)
            row = connection.execute(
                """SELECT p.revision,p.current_version,p.draft_json,p.draft_hash,
                          t.id AS test_id,t.profile_revision,t.draft_hash AS test_hash,
                          t.document_id,t.source_fingerprint,t.passed
                   FROM document_label_profiles p LEFT JOIN document_label_profile_test_runs t
                     ON t.id=? AND t.target_id=p.target_id WHERE p.target_id=?""",
                (test_run_id, target_id),
            ).fetchone()
        if row is None:
            raise RuleNotFound(target_id)
        if int(row["revision"]) != expected_revision:
            raise RuleRevisionConflict("O perfil mudou antes da publicação")
        if row["test_id"] is None or row["test_hash"] != row["draft_hash"] or int(row["profile_revision"]) != expected_revision:
            raise RuleTestConflict("O teste não corresponde à versão atual do perfil")
        if not row["passed"]:
            raise RuleTestConflict("Corrija rótulos ausentes ou ambíguos antes de publicar")
        profile = validate_label_profile(json.loads(row["draft_json"]))
        source = self.document_service.extract_source_text(row["document_id"])
        extracted = extract_labeled_fields(source["text"], profile)
        fingerprint = _label_profile_fingerprint(source, row["draft_hash"], extracted)
        if fingerprint != row["source_fingerprint"]:
            raise RuleTestConflict("A leitura do documento de teste mudou; teste o perfil novamente")
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_label_profile_schema(connection)
                current = connection.execute(
                    """SELECT p.revision,p.current_version,p.draft_hash,t.passed,t.source_fingerprint
                       FROM document_label_profiles p JOIN document_label_profile_test_runs t
                         ON t.id=? AND t.target_id=p.target_id WHERE p.target_id=?""",
                    (test_run_id, target_id),
                ).fetchone()
                if current is None or int(current["revision"]) != expected_revision or current["draft_hash"] != row["draft_hash"]:
                    raise RuleRevisionConflict("O perfil mudou durante a publicação")
                target = connection.execute(
                    "SELECT active FROM document_targets WHERE id=?", (target_id,)
                ).fetchone()
                if target is None:
                    raise RuleNotFound(target_id)
                if not target["active"]:
                    raise ValueError("Ative o cadastro antes de publicar o perfil de leitura")
                if not current["passed"] or current["source_fingerprint"] != fingerprint:
                    raise RuleTestConflict("O teste do perfil deixou de ser válido")
                version = int(current["current_version"]) + 1
                connection.execute(
                    """INSERT INTO document_label_profile_versions
                       (id,target_id,version,profile_hash,profile_json,test_run_id,created_at)
                       VALUES(?,?,?,?,?,?,?)""",
                    (str(uuid4()), target_id, version, row["draft_hash"], row["draft_json"], test_run_id, now),
                )
                connection.execute(
                    """UPDATE document_label_profiles SET current_version=?,enabled=1,updated_at=?
                       WHERE target_id=?""",
                    (version, now, target_id),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_label_profile(target_id)

    def set_label_profile_enabled(
        self, target_id: str, *, expected_revision: int, enabled: bool
    ) -> dict[str, Any]:
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_label_profile_schema(connection)
                row = connection.execute(
                    """SELECT p.revision,p.current_version,p.enabled,t.active
                       FROM document_label_profiles p JOIN document_targets t ON t.id=p.target_id
                       WHERE p.target_id=?""",
                    (target_id,),
                ).fetchone()
                if row is None:
                    raise RuleNotFound(target_id)
                if int(row["revision"]) != expected_revision:
                    raise RuleRevisionConflict("O perfil mudou; recarregue antes de alterar a ativação")
                if enabled and (not row["active"] or int(row["current_version"]) < 1):
                    raise ValueError("Publique um perfil testado para este cadastro antes de ativá-lo")
                if bool(row["enabled"]) != enabled:
                    connection.execute(
                        """UPDATE document_label_profiles SET enabled=?,revision=revision+1,updated_at=?
                           WHERE target_id=?""",
                        (int(enabled), now, target_id),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_label_profile(target_id)

    def label_fields_for_document(self, document_id: str, target_id: str) -> dict[str, Any]:
        if self.document_service is None:
            return {"fields": [], "diagnostics": [], "version": 0, "profile_hash": None}
        if self.document_service.get_document(document_id) is None:
            raise RuleNotFound(document_id)
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            if connection.execute(
                "SELECT 1 FROM document_targets WHERE id=?", (target_id,)
            ).fetchone() is None:
                raise RuleNotFound(target_id)
        row = self._current_label_profile(target_id)
        if row is None:
            return {"fields": [], "diagnostics": [], "version": 0, "profile_hash": None}
        source = self.document_service.extract_source_text(document_id)
        extracted = extract_labeled_fields(source["text"], json.loads(row["profile_json"]))
        return {**extracted, "version": int(row["version"]), "profile_hash": row["profile_hash"]}

    def _current_label_profile(self, target_id: str) -> sqlite3.Row | None:
        with closing(self.database.connect()) as connection:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_label_profiles'"
            ).fetchone()
            if table is None:
                return None
            return connection.execute(
                """SELECT v.version,v.profile_hash,v.profile_json FROM document_label_profiles p
                   JOIN document_label_profile_versions v
                     ON v.target_id=p.target_id AND v.version=p.current_version
                   JOIN document_targets t ON t.id=p.target_id AND t.active=1
                   WHERE p.target_id=? AND p.enabled=1 AND p.current_version>0""",
                (target_id,),
            ).fetchone()

    def _enrich_document_for_target(
        self, document: dict[str, Any], target_id: str
    ) -> dict[str, Any]:
        profile = self._current_label_profile(target_id)
        result = {
            **document,
            "fields": dict(document["fields"]),
            "label_profile_hash": str(profile["profile_hash"]) if profile else "",
            "label_profile_fields": [],
            "label_profile_version": int(profile["version"]) if profile else 0,
        }
        if profile is None or self.document_service is None:
            return result
        try:
            extracted = self.label_fields_for_document(document["id"], target_id)
        except (ValueError, DocumentFileUnavailable, DocumentNotFound):
            result["label_profile_diagnostics"] = [
                {"field_key": "*", "status": "source_text_unavailable"}
            ]
            return result
        result["label_profile_fields"] = extracted["fields"]
        result["label_profile_diagnostics"] = extracted["diagnostics"]
        for candidate in extracted["fields"]:
            key = candidate["field_key"]
            existing = result["fields"].get(key)
            if existing is None or not str(existing.get("value", "")).strip():
                result["fields"][key] = {
                    "value": candidate["normalized_value"],
                    "evidence": candidate["evidence"],
                    "method": candidate["method"],
                }
            elif normalize_field_value(key, str(existing.get("value", ""))) != normalize_field_value(
                key, str(candidate["normalized_value"])
            ):
                result["fields"][key] = {
                    "value": "",
                    "evidence": "Conflito entre o leitor geral e o perfil por rótulo",
                    "method": "conflict",
                }
        return result

    @staticmethod
    def _require_label_profile_schema(connection: sqlite3.Connection) -> None:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_label_profiles'"
        ).fetchone()
        if row is None:
            raise RulesSchemaUnavailable(
                "Os perfis por rótulo ainda não foram inicializados. Feche o app e execute financial-interpreter init-documents."
            )

    def list_rules(self) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            rows = connection.execute(
                """SELECT r.id,r.name,r.revision,r.current_version,r.enabled,r.created_at,r.updated_at,
                          d.draft_json,d.draft_hash,
                          v.rule_json AS published_json,v.draft_hash AS published_hash,
                          (SELECT MAX(created_at) FROM document_rule_test_runs t WHERE t.rule_id=r.id) AS last_test_at
                   FROM document_rules r
                   LEFT JOIN document_rule_drafts d ON d.rule_id=r.id
                   LEFT JOIN document_rule_versions v ON v.rule_id=r.id AND v.version=r.current_version
                   ORDER BY r.updated_at DESC,r.name COLLATE NOCASE"""
            ).fetchall()
        return [self._rule_summary(row) for row in rows]

    def save_draft(self, value: dict[str, Any], rule_id: str | None = None, expected_revision: int | None = None) -> dict[str, Any]:
        rule = validate_rule(value)
        digest = content_hash(rule)
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                target_id = rule["actions"].get("account_id") or rule["actions"].get("subject_id")
                target = connection.execute(
                    "SELECT target_kind,category,active FROM document_targets WHERE id=?", (target_id,)
                ).fetchone()
                expected_kind = "account" if "account_id" in rule["actions"] else "subject"
                if target is None or not target["active"] or target["target_kind"] != expected_kind or target["category"] != rule["actions"]["document_category"]:
                    raise ValueError("Selecione uma conta ou assunto ativo da categoria indicada")
                if rule_id is None:
                    rule_id = str(uuid4())
                    connection.execute(
                        """INSERT INTO document_rules(id,name,revision,current_version,enabled,created_at,updated_at)
                           VALUES(?,?,1,0,0,?,?)""",
                        (rule_id, rule["name"], now, now),
                    )
                    revision = 1
                else:
                    row = connection.execute(
                        "SELECT revision FROM document_rules WHERE id=?", (rule_id,)
                    ).fetchone()
                    if row is None:
                        raise RuleNotFound(rule_id)
                    revision = int(row["revision"])
                    if expected_revision != revision:
                        raise RuleRevisionConflict(
                            f"A revisão atual é {revision}; recarregue a regra antes de salvar."
                        )
                    revision += 1
                    connection.execute(
                        "UPDATE document_rules SET name=?,revision=?,updated_at=? WHERE id=?",
                        (rule["name"], revision, now, rule_id),
                    )
                connection.execute(
                    """INSERT INTO document_rule_drafts(rule_id,draft_json,draft_hash,updated_at)
                       VALUES(?,?,?,?) ON CONFLICT(rule_id) DO UPDATE SET
                       draft_json=excluded.draft_json,draft_hash=excluded.draft_hash,updated_at=excluded.updated_at""",
                    (rule_id, canonical_json(rule), digest, now),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_rule(str(rule_id))

    def get_rule(self, rule_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            row = connection.execute(
                """SELECT r.id,r.name,r.revision,r.current_version,r.enabled,r.created_at,r.updated_at,
                          d.draft_json,d.draft_hash,
                          v.rule_json AS published_json,v.draft_hash AS published_hash
                   FROM document_rules r LEFT JOIN document_rule_drafts d ON d.rule_id=r.id
                   LEFT JOIN document_rule_versions v ON v.rule_id=r.id AND v.version=r.current_version
                   WHERE r.id=?""",
                (rule_id,),
            ).fetchone()
        if row is None:
            raise RuleNotFound(rule_id)
        return self._rule_summary(row)

    def test_rule(
        self, rule_id: str, *, expected_revision: int, draft_hash: str,
        positive_ids: list[str], negative_ids: list[str],
    ) -> dict[str, Any]:
        if not positive_ids or not negative_ids:
            raise ValueError("Inclua ao menos um exemplo positivo e um negativo")
        if len(positive_ids) > 20 or len(negative_ids) > 20 or set(positive_ids) & set(negative_ids):
            raise ValueError("Use até 20 documentos diferentes em cada grupo de teste")
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            row = connection.execute(
                """SELECT r.revision,d.draft_json,d.draft_hash FROM document_rules r
                   JOIN document_rule_drafts d ON d.rule_id=r.id WHERE r.id=?""",
                (rule_id,),
            ).fetchone()
            if row is None:
                raise RuleNotFound(rule_id)
            if int(row["revision"]) != expected_revision or str(row["draft_hash"]) != draft_hash:
                raise RuleRevisionConflict("O rascunho mudou. Recarregue e repita o teste.")
            rule = json.loads(row["draft_json"])
            example_ids = set(rule["example_document_ids"])
            if not (example_ids & set(positive_ids)):
                raise ValueError("Inclua como positivo ao menos um documento usado como exemplo")
            documents = self._load_test_documents(connection, positive_ids + negative_ids)
            if set(documents) != set(positive_ids + negative_ids):
                raise ValueError("Um ou mais documentos de teste não foram encontrados")
            target_id = rule["actions"].get("account_id") or rule["actions"].get("subject_id")
            documents = {
                document_id: self._enrich_document_for_target(document, target_id)
                for document_id, document in documents.items()
            }
            positive = [self._evaluate_document(rule, documents[item]) for item in positive_ids]
            negative = [self._evaluate_document(rule, documents[item]) for item in negative_ids]
            positives_passed = all(item["decision"] == "match" for item in positive)
            negatives_passed = all(item["decision"] == "no_match" for item in negative)
            fingerprint = _source_fingerprint(documents)
            result = {
                "positive_passed": positives_passed,
                "negative_passed": negatives_passed,
                "can_publish": positives_passed and negatives_passed,
                "positive": positive,
                "negative": negative,
                "warnings": self._rule_warnings(rule),
                "label_profile_hash": next(iter(documents.values())).get("label_profile_hash", ""),
            }
            test_id = str(uuid4())
            connection.execute(
                """INSERT INTO document_rule_test_runs
                   (id,rule_id,rule_revision,draft_hash,source_fingerprint,positive_passed,
                    negative_passed,results_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    test_id, rule_id, expected_revision, draft_hash, fingerprint,
                    int(positives_passed), int(negatives_passed), canonical_json(result), _now(),
                ),
            )
            return {"id": test_id, **result}

    def publish_rule(self, rule_id: str, *, expected_revision: int, test_run_id: str) -> dict[str, Any]:
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                row = connection.execute(
                    """SELECT r.revision,r.current_version,d.draft_json,d.draft_hash,
                              t.draft_hash AS test_hash,t.rule_revision,t.source_fingerprint,
                              t.positive_passed,t.negative_passed,t.results_json
                       FROM document_rules r JOIN document_rule_drafts d ON d.rule_id=r.id
                       LEFT JOIN document_rule_test_runs t ON t.id=? AND t.rule_id=r.id
                       WHERE r.id=?""",
                    (test_run_id, rule_id),
                ).fetchone()
                if row is None:
                    raise RuleNotFound(rule_id)
                if int(row["revision"]) != expected_revision:
                    raise RuleRevisionConflict("O rascunho mudou antes da publicação")
                if row["test_hash"] != row["draft_hash"] or row["rule_revision"] != expected_revision:
                    raise RuleTestConflict("O teste não corresponde à versão atual do rascunho")
                if not row["positive_passed"] or not row["negative_passed"]:
                    raise RuleTestConflict("A regra precisa passar os exemplos positivo e negativo")
                rule = validate_rule(json.loads(row["draft_json"]))
                test_result = json.loads(row["results_json"])
                target_id = rule["actions"].get("account_id") or rule["actions"].get("subject_id")
                tested_documents = self._load_test_documents_from_result(connection, test_result)
                tested_documents = {
                    document_id: self._enrich_document_for_target(document, target_id)
                    for document_id, document in tested_documents.items()
                }
                profile_hashes = {
                    str(document.get("label_profile_hash", ""))
                    for document in tested_documents.values()
                }
                if profile_hashes != {str(test_result.get("label_profile_hash", ""))}:
                    raise RuleTestConflict("O perfil por rótulo mudou; teste a regra novamente")
                current_fingerprint = _source_fingerprint(tested_documents)
                if current_fingerprint != row["source_fingerprint"]:
                    raise RuleTestConflict("A leitura de um documento de teste mudou; execute o teste novamente")
                target = target_id
                target_row = connection.execute(
                    """SELECT target_kind,category,active FROM document_targets WHERE id=?""",
                    (target,),
                ).fetchone()
                expected_kind = "account" if "account_id" in rule["actions"] else "subject"
                if target_row is None or target_row["target_kind"] != expected_kind or target_row["category"] != rule["actions"]["document_category"]:
                    raise RuleTestConflict("O destino cadastrado não corresponde à categoria da regra")
                if not target_row["active"]:
                    raise RuleTestConflict("Ative o cadastro de destino antes de publicar a regra")
                version = int(row["current_version"]) + 1
                connection.execute(
                    """INSERT INTO document_rule_versions
                       (id,rule_id,version,draft_hash,rule_json,test_run_id,created_at)
                       VALUES(?,?,?,?,?,?,?)""",
                    (str(uuid4()), rule_id, version, row["draft_hash"], row["draft_json"], test_run_id, now),
                )
                # Publicação só habilita sugestões locais. O contrato do DSL fixa
                # automatic_archive=false e não existe executor remoto neste lote.
                connection.execute(
                    "UPDATE document_rules SET current_version=?,enabled=1,updated_at=? WHERE id=?",
                    (version, now, rule_id),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_rule(rule_id)

    def set_rule_enabled(
        self, rule_id: str, *, expected_revision: int, enabled: bool
    ) -> dict[str, Any]:
        """Ativa/desativa sugestões sem alterar versões publicadas ou mover arquivos."""
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                row = connection.execute(
                    "SELECT revision,current_version,enabled FROM document_rules WHERE id=?",
                    (rule_id,),
                ).fetchone()
                if row is None:
                    raise RuleNotFound(rule_id)
                if int(row["revision"]) != expected_revision:
                    raise RuleRevisionConflict(
                        f"A revisão atual é {row['revision']}; recarregue a regra antes de alterar o estado."
                    )
                if enabled and int(row["current_version"]) < 1:
                    raise ValueError("Publique e teste a regra antes de ativá-la")
                if bool(row["enabled"]) != enabled:
                    connection.execute(
                        "UPDATE document_rules SET enabled=?,revision=revision+1,updated_at=? WHERE id=?",
                        (1 if enabled else 0, now, rule_id),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_rule(rule_id)

    def suggest_document(self, document_id: str) -> dict[str, Any]:
        """Retorna sugestões locais das versões publicadas; nunca confirma nem arquiva."""
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            documents = self._load_test_documents(connection, [document_id])
            document = documents.get(document_id)
            if document is None:
                raise RuleNotFound(document_id)
            versions = connection.execute(
                """SELECT r.id AS rule_id,r.name,v.version,v.draft_hash,v.rule_json
                   FROM document_rules r JOIN document_rule_versions v
                     ON v.rule_id=r.id AND v.version=r.current_version
                   WHERE r.enabled=1 AND r.current_version>0
                   ORDER BY r.id"""
            ).fetchall()
            ruleset: list[tuple[str, int, str, str]] = []
            candidates: list[dict[str, Any]] = []
            profiled_documents: dict[str, dict[str, Any]] = {}
            for row in versions:
                rule = validate_rule(json.loads(row["rule_json"]))
                target_id = rule["actions"].get("account_id") or rule["actions"].get("subject_id")
                profile_document = profiled_documents.get(target_id)
                if profile_document is None:
                    profile_document = self._enrich_document_for_target(document, target_id)
                    profiled_documents[target_id] = profile_document
                ruleset.append((row["rule_id"], int(row["version"]), row["draft_hash"], profile_document["label_profile_hash"]))
                result = self._evaluate_document(rule, profile_document)
                if result["decision"] == "no_match":
                    continue
                target_record = self._target_for_preview(target_id)
                if target_record is None:
                    result["decision"] = "needs_data"
                    result["destination_preview"] = None
                    result["warning"] = "O destino cadastrado está inativo ou sem versão atual."
                elif target_record["category"] != rule["actions"]["document_category"]:
                    result["decision"] = "needs_data"
                    result["destination_preview"] = None
                    result["warning"] = "A categoria do destino mudou desde a publicação da regra."
                result.update({
                    "rule_id": row["rule_id"],
                    "rule_name": row["name"],
                    "rule_version": int(row["version"]),
                    "rule_hash": row["draft_hash"],
                    "target_id": target_id,
                    "category": rule["actions"]["document_category"],
                    "period_field": rule["period_strategy"]["field"],
                })
                candidates.append(result)

        matches = [item for item in candidates if item["decision"] == "match"]
        uncertain = [item for item in candidates if item["decision"] == "needs_data"]
        matched_destinations = {
            (item["target_id"], item["category"], item["period_field"]) for item in matches
        }
        if len(matched_destinations) > 1:
            status = "conflict"
            selected = None
        elif matches:
            status = "suggested"
            selected = matches[0]
        elif uncertain:
            status = "needs_data"
            selected = None
        else:
            status = "no_match"
            selected = None
        selected_target = self._target_for_preview(selected["target_id"]) if selected else None
        destination = None
        if selected and selected_target and selected["period"]:
            year, month = selected["period"].split("-")
            destination = ["Documentos", selected_target["category"], selected_target["folder_label"], year, month]
        return {
            "status": status,
            "document_id": document_id,
            "ruleset_hash": content_hash(ruleset),
            "candidates": candidates,
            "selected": None if selected is None else {
                "category": selected["category"],
                "document_type": selected["document_type"],
                "target_id": selected["target_id"],
                "target_name": selected_target["name"] if selected_target else "",
                "folder_label": selected_target["folder_label"] if selected_target else "",
                "period": selected["period"],
                "period_field": selected["period_field"],
                "destination_preview": destination,
                "rule_ids": [item["rule_id"] for item in matches],
                "rule_versions": [
                    {"rule_id": item["rule_id"], "version": item["rule_version"], "hash": item["rule_hash"]}
                    for item in matches
                ],
                "strong_identity": all(
                    item["strong_identity"] and not item["weak_identity_match"] for item in matches
                ),
            },
            "requires_human_confirmation": True,
            "automatic_archive": False,
        }

    def _load_test_documents(self, connection: sqlite3.Connection, ids: list[str]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for document_id in ids:
            row = connection.execute(
                """SELECT d.id,d.primary_original_name,b.sha256,e.extractor_id,e.extractor_version,
                          e.input_sha256,e.output_json,e.status
                   FROM documents d JOIN document_blobs b ON b.id=d.blob_id
                   LEFT JOIN document_extractions e ON e.document_id=d.id
                   WHERE d.id=? ORDER BY e.started_at DESC,e.id DESC LIMIT 1""",
                (document_id,),
            ).fetchone()
            if row is None:
                continue
            output = json.loads(row["output_json"] or "{}")
            field_values: dict[str, dict[str, Any]] = {}
            document_type = "unknown"
            for field in output.get("fields", []):
                key = str(field.get("field_key", ""))
                normalized = field.get("normalized_value")
                if not key or not isinstance(normalized, str) or not normalized.strip():
                    continue
                field_values.setdefault(key, {
                    "value": normalized,
                    "evidence": field.get("evidence"),
                    "method": field.get("method"),
                })
                if key == "document_type" and normalized in {"bill", "payment_receipt", "bank_slip", "nfe", "nfce", "nfse", "receipt", "other"}:
                    document_type = normalized
            result[document_id] = {
                "id": document_id,
                "name": row["primary_original_name"],
                "sha256": row["sha256"],
                "extractor_id": row["extractor_id"],
                "extractor_version": row["extractor_version"],
                "input_sha256": row["input_sha256"],
                "output_json": row["output_json"] or "{}",
                "fields": field_values,
                "document_type": document_type,
            }
        return result

    def _load_test_documents_from_result(self, connection: sqlite3.Connection, result: dict[str, Any]) -> dict[str, dict[str, Any]]:
        ids = [item["document_id"] for group in ("positive", "negative") for item in result.get(group, [])]
        documents = self._load_test_documents(connection, ids)
        if set(documents) != set(ids):
            raise RuleTestConflict("Um documento de teste deixou de estar disponível")
        return documents

    def _evaluate_document(self, rule: dict[str, Any], document: dict[str, Any]) -> dict[str, Any]:
        evaluation = evaluate_rule(rule, document["fields"], document["document_type"])
        period_field = rule["period_strategy"]["field"]
        period_data = document["fields"].get(period_field)
        period = period_data.get("value") if isinstance(period_data, dict) else None
        if period_field == "issued_on" and isinstance(period, str):
            period = period[:7] if re.match(r"^20\d{2}-\d{2}", period) else None
        if not _valid_period(period):
            period = None
        group_details = list(evaluation.groups)
        strong = any(is_strong_identity_group(group) and group["state"] == "true" for group in group_details)
        weak_match = any(
            group["state"] == "true" and not is_strong_identity_group(group)
            for group in group_details
        )
        destination = None
        if evaluation.state == "true" and period:
            action = rule["actions"]
            target_id = action.get("account_id") or action.get("subject_id")
            target = self._target_for_preview(target_id)
            if target:
                year, month = period.split("-")
                destination = ["Documentos", target["category"], target["folder_label"], year, month]
        decision = {"true": "match", "false": "no_match", "unknown": "needs_data"}[evaluation.state]
        return {
            "document_id": document["id"],
            "name": document["name"],
            "decision": decision,
            "document_type": document["document_type"],
            "groups": group_details,
            "period": period,
            "destination_preview": destination,
            "strong_identity": strong,
            "weak_identity_match": weak_match,
            "automatic_archive": False,
            "source_sha256": document["sha256"],
            "extractor_id": document["extractor_id"],
            "extractor_version": document["extractor_version"],
            "input_sha256": document["input_sha256"],
            "label_profile_hash": document.get("label_profile_hash", ""),
            "label_profile_version": document.get("label_profile_version", 0),
        }

    def _target_for_preview(self, target_id: str) -> dict[str, Any] | None:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            row = connection.execute(
                """SELECT t.name,t.category,d.folder_label FROM document_targets t
                   JOIN document_target_destinations d ON d.target_id=t.id AND d.is_current=1
                   WHERE t.id=? AND t.active=1""", (target_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _rule_warnings(rule: dict[str, Any]) -> list[str]:
        warnings = []
        for index, group in enumerate(rule["any_of"], start=1):
            if not is_strong_identity_group(group):
                warnings.append(f"A alternativa {index} não contém identidade forte; servirá apenas para sugestão.")
            if any(item["op"] == "contains" for item in group["all_of"]):
                warnings.append(f"A alternativa {index} usa correspondência parcial de texto, que pode gerar falsos positivos.")
        if len(rule["any_of"]) > 1:
            warnings.append("Cada alternativa OR é avaliada separadamente; uma alternativa fraca não herda a força de outra.")
        return warnings

    @staticmethod
    def _target_json(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "kind": row["target_kind"], "name": row["name"],
            "category": row["category"], "active": bool(row["active"]),
            "revision": int(row["revision"]), "folder_label": row["folder_label"],
            "destination_version": row["destination_version"],
            "period_layout": row["period_layout"],
            "destination_sample": ["Documentos", row["category"], row["folder_label"], "AAAA", "MM"],
            "drive_configured": False,
        }

    @staticmethod
    def _rule_summary(row: sqlite3.Row) -> dict[str, Any]:
        draft = json.loads(row["draft_json"]) if row["draft_json"] else None
        published = json.loads(row["published_json"]) if row["published_json"] else None
        return {
            "id": row["id"], "name": row["name"], "revision": int(row["revision"]),
            "current_version": int(row["current_version"]), "enabled": bool(row["enabled"]),
            "draft": draft, "draft_hash": row["draft_hash"],
            "published": published, "published_hash": row["published_hash"],
            "last_test_at": row["last_test_at"] if "last_test_at" in row.keys() else None,
            "automatic_archive": False,
        }

    @staticmethod
    def _validate_target(kind: str, name: str, folder_label: str, category: str) -> None:
        if kind not in {"account", "subject"}:
            raise ValueError("Tipo de cadastro inválido")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
            raise ValueError("O nome deve ter de 1 a 120 caracteres")
        if not isinstance(folder_label, str) or not 1 <= len(folder_label.strip()) <= 120:
            raise ValueError("Informe um nome lógico de pasta de 1 a 120 caracteres")
        if any(char in folder_label for char in ("/", "\\", "\x00")) or folder_label.strip() in {".", ".."}:
            raise ValueError("O nome lógico de pasta deve ser um único componente")
        if kind == "account" and category != "Contas":
            raise ValueError("Conta recorrente usa a categoria Contas")
        if kind == "subject" and category not in {"Notas fiscais", "Outros"}:
            raise ValueError("Assunto avulso usa Notas fiscais ou Outros")

    @staticmethod
    def _check_destination_collision(
        connection: sqlite3.Connection,
        category: str,
        folder_label: str,
        allow_shared: bool,
        *,
        except_target_id: str | None = None,
    ) -> None:
        query = """SELECT 1 FROM document_targets t
                   JOIN document_target_destinations d ON d.target_id=t.id AND d.is_current=1
                   WHERE t.category=? AND d.folder_label=? COLLATE NOCASE"""
        parameters: tuple[object, ...] = (category, folder_label)
        if except_target_id is not None:
            query += " AND t.id<>?"
            parameters += (except_target_id,)
        if connection.execute(query, parameters).fetchone() and not allow_shared:
            raise ValueError(
                "Outra conta ou assunto usa essa pasta. Confirme explicitamente o compartilhamento para continuar."
            )


def _source_fingerprint(documents: dict[str, dict[str, Any]]) -> str:
    sources = [
        (item["id"], item["sha256"], item["extractor_id"], item["extractor_version"],
         item["input_sha256"], hashlib.sha256(item["output_json"].encode("utf-8")).hexdigest(),
         item.get("label_profile_hash", ""),
         hashlib.sha256(canonical_json({
             "fields": item.get("label_profile_fields", []),
             "diagnostics": item.get("label_profile_diagnostics", []),
         }).encode("utf-8")).hexdigest())
        for item in documents.values()
    ]
    return hashlib.sha256(canonical_json(sorted(sources)).encode("utf-8")).hexdigest()


def _label_profile_fingerprint(
    source: dict[str, str], profile_hash: str, extracted: dict[str, Any]
) -> str:
    source_digest = hashlib.sha256(source["text"].encode("utf-8")).hexdigest()
    payload = {
        "document_sha256": source["sha256"],
        "extractor_id": source["extractor_id"],
        "extractor_version": source["extractor_version"],
        "source_text_sha256": source_digest,
        "profile_hash": profile_hash,
        "fields": extracted["fields"],
        "diagnostics": extracted["diagnostics"],
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _valid_period(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", value))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


__all__ = [
    "RuleNotFound", "RuleRevisionConflict", "RuleService", "RuleTestConflict",
    "RulesSchemaUnavailable",
]
