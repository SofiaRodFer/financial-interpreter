"""Owner-scoped PostgreSQL adapter for deterministic rule draft CRUD."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from ...modules.documents.rule_drafts import DocumentRuleDraftRepository, rule_summary
from ...modules.documents.rule_engine import canonical_json
from ...modules.documents.target_errors import (
    RuleNotFound,
    RuleRevisionConflict,
    RulesSchemaUnavailable,
)
from .session import PostgresDatabase


class PostgresDocumentRuleDraftRepository(DocumentRuleDraftRepository):
    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        try:
            self._owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id must be a valid UUID") from None

    def is_ready(self) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """SELECT to_regclass('docstore.document_rules') IS NOT NULL,
                          to_regclass('docstore.document_rule_drafts') IS NOT NULL"""
            ).fetchone()
        return bool(row[0] and row[1])

    def list_rules(self) -> list[dict[str, Any]]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """SELECT r.id,r.name,r.revision,r.current_version,r.enabled,
                          d.draft_json,d.draft_hash,v.rule_json AS published_json,
                          v.draft_hash AS published_hash,
                          (SELECT MAX(t.created_at) FROM docstore.document_rule_test_runs t
                           WHERE t.owner_id=r.owner_id AND t.rule_id=r.id) AS last_test_at
                   FROM docstore.document_rules r
                   LEFT JOIN docstore.document_rule_drafts d
                     ON d.owner_id=r.owner_id AND d.rule_id=r.id
                   LEFT JOIN docstore.document_rule_versions v
                     ON v.owner_id=r.owner_id AND v.rule_id=r.id
                    AND v.version=r.current_version
                   WHERE r.owner_id=%s
                   ORDER BY r.updated_at DESC,lower(r.name),r.id""",
                (self._owner_id,),
            ).fetchall()
        return [self._summary(row) for row in rows]

    def get_rule(self, rule_id: str) -> dict[str, Any]:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """SELECT r.id,r.name,r.revision,r.current_version,r.enabled,
                          d.draft_json,d.draft_hash,v.rule_json AS published_json,
                          v.draft_hash AS published_hash
                   FROM docstore.document_rules r
                   LEFT JOIN docstore.document_rule_drafts d
                     ON d.owner_id=r.owner_id AND d.rule_id=r.id
                   LEFT JOIN docstore.document_rule_versions v
                     ON v.owner_id=r.owner_id AND v.rule_id=r.id
                    AND v.version=r.current_version
                   WHERE r.owner_id=%s AND r.id=%s""",
                (self._owner_id, rule_id),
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
        try:
            with self._database.owner_transaction(self._owner_id) as connection:
                self._require_schema(connection)
                current_revision = None
                if not new_rule:
                    row = connection.execute(
                        """SELECT revision FROM docstore.document_rules
                           WHERE owner_id=%s AND id=%s FOR UPDATE""",
                        (self._owner_id, rule_id),
                    ).fetchone()
                    if row is None:
                        raise RuleNotFound(rule_id)
                    current_revision = int(row[0])
                    if expected_revision != current_revision:
                        raise RuleRevisionConflict(
                            f"A revisão atual é {current_revision}; recarregue a regra antes de salvar."
                        )

                target_id = rule["actions"].get("account_id") or rule["actions"].get(
                    "subject_id"
                )
                target = connection.execute(
                    """SELECT target_kind,category,active
                       FROM docstore.document_targets
                       WHERE owner_id=%s AND id=%s FOR SHARE""",
                    (self._owner_id, target_id),
                ).fetchone()
                expected_kind = (
                    "account" if "account_id" in rule["actions"] else "subject"
                )
                if (
                    target is None
                    or not target[2]
                    or target[0] != expected_kind
                    or target[1] != rule["actions"]["document_category"]
                ):
                    raise ValueError(
                        "Selecione uma conta ou assunto ativo da categoria indicada"
                    )

                if new_rule:
                    connection.execute(
                        """INSERT INTO docstore.document_rules
                           (owner_id,id,name,revision,current_version,enabled,created_at,updated_at)
                           VALUES (%s,%s,%s,1,0,FALSE,%s,%s)""",
                        (
                            self._owner_id,
                            rule_id,
                            rule["name"],
                            now,
                            now,
                        ),
                    )
                else:
                    connection.execute(
                        """UPDATE docstore.document_rules
                           SET name=%s,revision=revision+1,updated_at=%s
                           WHERE owner_id=%s AND id=%s""",
                        (rule["name"], now, self._owner_id, rule_id),
                    )

                connection.execute(
                    """INSERT INTO docstore.document_rule_drafts
                       (owner_id,rule_id,draft_json,draft_hash,updated_at)
                       VALUES (%s,%s,%s::jsonb,%s,%s)
                       ON CONFLICT (owner_id,rule_id) DO UPDATE SET
                         draft_json=EXCLUDED.draft_json,
                         draft_hash=EXCLUDED.draft_hash,
                         updated_at=EXCLUDED.updated_at""",
                    (
                        self._owner_id,
                        rule_id,
                        canonical_json(rule),
                        draft_hash,
                        now,
                    ),
                )
        except Exception as error:
            if getattr(error, "sqlstate", None) == "23505":
                raise ValueError(
                    "Não foi possível salvar o rascunho da regra"
                ) from error
            raise
        return self.get_rule(rule_id)

    def _require_schema(self, connection: Any) -> None:
        row = connection.execute(
            """SELECT to_regclass('docstore.document_rules') IS NOT NULL,
                      to_regclass('docstore.document_rule_drafts') IS NOT NULL"""
        ).fetchone()
        if not row[0] or not row[1]:
            raise RulesSchemaUnavailable(
                "As regras documentais não foram inicializadas."
            )

    @staticmethod
    def _summary(row: tuple[Any, ...]) -> dict[str, Any]:
        return rule_summary(
            rule_id=row[0],
            name=row[1],
            revision=row[2],
            current_version=row[3],
            enabled=row[4],
            draft=row[5],
            draft_hash=row[6],
            published=row[7],
            published_hash=row[8],
            last_test_at=row[9] if len(row) > 9 else None,
        )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


__all__ = ["PostgresDocumentRuleDraftRepository"]
