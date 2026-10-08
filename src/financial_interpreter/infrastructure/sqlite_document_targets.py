"""SQLite adapter for the document target repository port."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ..modules.documents.target_errors import (
    RuleNotFound,
    RuleRevisionConflict,
    RulesSchemaUnavailable,
)
from ..modules.documents.targets import DocumentTargetRepository
from .database import DocumentsDatabase


class SQLiteDocumentTargetRepository(DocumentTargetRepository):
    def __init__(self, database: DocumentsDatabase) -> None:
        self.database = database

    def is_ready(self) -> bool:
        if not self.database.path.is_file():
            return False
        try:
            with closing(
                sqlite3.connect(
                    f"{self.database.path.as_uri()}?mode=ro", uri=True
                )
            ) as connection:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
            return {
                "document_targets",
                "document_target_destinations",
            }.issubset(tables)
        except sqlite3.Error:
            return False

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
        return [_target_json(row) for row in rows]

    def create_target(
        self,
        kind: str,
        name: str,
        folder_label: str,
        category: str,
        *,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]:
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
        now = _now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_schema(connection)
                row = connection.execute(
                    """SELECT t.revision,t.category,d.version,d.folder_label
                       FROM document_targets t LEFT JOIN document_target_destinations d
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
                if (
                    old_folder != folder_label.strip()
                    or str(row["category"]) != category
                ):
                    self._check_destination_collision(
                        connection,
                        category,
                        folder_label.strip(),
                        allow_shared_destination,
                        except_target_id=target_id,
                    )
                    connection.execute(
                        """UPDATE document_target_destinations SET is_current=0
                           WHERE target_id=? AND is_current=1""",
                        (target_id,),
                    )
                    connection.execute(
                        """INSERT INTO document_target_destinations
                           (id,target_id,version,folder_label,period_layout,is_current,created_at)
                           VALUES(?,?,?,?, 'YYYY/MM',1,?)""",
                        (
                            str(uuid4()),
                            target_id,
                            int(row["version"] or 0) + 1,
                            folder_label.strip(),
                            now,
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

    @staticmethod
    def _require_schema(connection: sqlite3.Connection) -> None:
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_targets'"
            ).fetchone()
            is None
        ):
            raise RulesSchemaUnavailable(
                "O cadastro e as regras ainda não foram inicializados. "
                "Feche o app e execute financial-interpreter init-documents."
            )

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
                   JOIN document_target_destinations d
                     ON d.target_id=t.id AND d.is_current=1
                   WHERE t.category=? AND d.folder_label=? COLLATE NOCASE"""
        parameters: tuple[object, ...] = (category, folder_label)
        if except_target_id is not None:
            query += " AND t.id<>?"
            parameters += (except_target_id,)
        if connection.execute(query, parameters).fetchone() and not allow_shared:
            raise ValueError(
                "Outra conta ou assunto usa essa pasta. Confirme explicitamente o compartilhamento para continuar."
            )


def _target_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["target_kind"],
        "name": row["name"],
        "category": row["category"],
        "active": bool(row["active"]),
        "revision": int(row["revision"]),
        "folder_label": row["folder_label"],
        "destination_version": row["destination_version"],
        "period_layout": row["period_layout"],
        "destination_sample": [
            "Documentos",
            row["category"],
            row["folder_label"],
            "AAAA",
            "MM",
        ],
        "drive_configured": False,
    }


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


__all__ = ["SQLiteDocumentTargetRepository"]
