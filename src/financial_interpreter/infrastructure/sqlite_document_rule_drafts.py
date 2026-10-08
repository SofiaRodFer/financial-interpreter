"""SQLite adapter for the document rule draft repository port."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ..modules.documents.rule_drafts import DocumentRuleDraftRepository, rule_summary
from ..modules.documents.rule_engine import canonical_json
from ..modules.documents.target_errors import (
    RuleNotFound,
    RuleRevisionConflict,
    RulesSchemaUnavailable,
)
from .database import DocumentsDatabase


class SQLiteDocumentRuleDraftRepository(DocumentRuleDraftRepository):
    def __init__(self, database: DocumentsDatabase) -> None:
        self.database = database

    def is_ready(self) -> bool:
        if not self.database.path.is_file():
            return False
        try:
            with closing(
                sqlite3.connect(f"{self.database.path.as_uri()}?mode=ro", uri=True)
            ) as connection:
                return (
                    connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_rule_versions'"
                    ).fetchone()
                    is not None
                )
        except sqlite3.Error:
            return False

    def list_rules(self) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            rows = connection.execute(
                """SELECT r.id,r.name,r.revision,r.current_version,r.enabled,
                          d.draft_json,d.draft_hash,v.rule_json AS published_json,
                          v.draft_hash AS published_hash,
                          (SELECT MAX(created_at) FROM document_rule_test_runs t
                           WHERE t.rule_id=r.id) AS last_test_at
                   FROM document_rules r
                   LEFT JOIN document_rule_drafts d ON d.rule_id=r.id
                   LEFT JOIN document_rule_versions v
                     ON v.rule_id=r.id AND v.version=r.current_version
                   ORDER BY r.updated_at DESC,r.name COLLATE NOCASE"""
            ).fetchall()
        return [self._summary(row) for row in rows]

    def get_rule(self, rule_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            self._require_schema(connection)
            row = connection.execute(
                """SELECT r.id,r.name,r.revision,r.current_version,r.enabled,
                          d.draft_json,d.draft_hash,v.rule_json AS published_json,
                          v.draft_hash AS published_hash
                   FROM document_rules r
                   LEFT JOIN document_rule_drafts d ON d.rule_id=r.id
                   LEFT JOIN document_rule_versions v
                     ON v.rule_id=r.id AND v.version=r.current_version
                   WHERE r.id=?""",
                (rule_id,),
            ).fetchone()
        if row is None:
            raise RuleNotFound(rule_id)
        return self._summary(row)

    def save_draft(
        self,
        rule: dict[str, Any],
        draft_hash: str,
        rule_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        now = _now()
        new_rule = rule_id is None
        rule_id = rule_id or str(uuid4())
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                self._require_active_target(connection, rule)
                if new_rule:
                    revision = 1
                    connection.execute(
                        """INSERT INTO document_rules
                           (id,name,revision,current_version,enabled,created_at,updated_at)
                           VALUES(?,?,1,0,0,?,?)""",
                        (rule_id, rule["name"], now, now),
                    )
                else:
                    row = connection.execute(
                        "SELECT revision FROM document_rules WHERE id=?", (rule_id,)
                    ).fetchone()
                    if row is None:
                        raise RuleNotFound(rule_id)
                    current_revision = int(row["revision"])
                    if expected_revision != current_revision:
                        raise RuleRevisionConflict(
                            f"A revisão atual é {current_revision}; recarregue a regra antes de salvar."
                        )
                    revision = current_revision + 1
                    connection.execute(
                        """UPDATE document_rules SET name=?,revision=?,updated_at=?
                           WHERE id=?""",
                        (rule["name"], revision, now, rule_id),
                    )
                connection.execute(
                    """INSERT INTO document_rule_drafts
                       (rule_id,draft_json,draft_hash,updated_at) VALUES(?,?,?,?)
                       ON CONFLICT(rule_id) DO UPDATE SET
                         draft_json=excluded.draft_json,
                         draft_hash=excluded.draft_hash,
                         updated_at=excluded.updated_at""",
                    (rule_id, canonical_json(rule), draft_hash, now),
                )
                connection.commit()
            except sqlite3.IntegrityError as error:
                connection.rollback()
                raise ValueError(
                    "Não foi possível salvar o rascunho da regra"
                ) from error
            except Exception:
                connection.rollback()
                raise
        return self.get_rule(rule_id)

    @staticmethod
    def _require_schema(connection: sqlite3.Connection) -> None:
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_rule_versions'"
            ).fetchone()
            is None
        ):
            raise RulesSchemaUnavailable(
                "As regras documentais ainda não foram inicializadas. "
                "Feche o app e execute financial-interpreter init-documents."
            )

    @staticmethod
    def _require_active_target(
        connection: sqlite3.Connection, rule: dict[str, Any]
    ) -> None:
        target_id = rule["actions"].get("account_id") or rule["actions"].get(
            "subject_id"
        )
        target = connection.execute(
            "SELECT target_kind,category,active FROM document_targets WHERE id=?",
            (target_id,),
        ).fetchone()
        expected_kind = "account" if "account_id" in rule["actions"] else "subject"
        if (
            target is None
            or not target["active"]
            or target["target_kind"] != expected_kind
            or target["category"] != rule["actions"]["document_category"]
        ):
            raise ValueError(
                "Selecione uma conta ou assunto ativo da categoria indicada"
            )

    @staticmethod
    def _summary(row: sqlite3.Row) -> dict[str, Any]:
        return rule_summary(
            rule_id=row["id"],
            name=row["name"],
            revision=row["revision"],
            current_version=row["current_version"],
            enabled=row["enabled"],
            draft=row["draft_json"],
            draft_hash=row["draft_hash"],
            published=row["published_json"],
            published_hash=row["published_hash"],
            last_test_at=row["last_test_at"] if "last_test_at" in row.keys() else None,
        )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


__all__ = ["SQLiteDocumentRuleDraftRepository"]
