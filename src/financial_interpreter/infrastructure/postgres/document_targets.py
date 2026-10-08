"""Owner-scoped PostgreSQL adapter for document destinations and targets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from ...modules.documents.target_errors import RuleNotFound, RuleRevisionConflict
from ...modules.documents.targets import (
    DocumentTargetRepository,
    validate_document_target,
)
from .session import PostgresDatabase


class PostgresDocumentTargetRepository(DocumentTargetRepository):
    """Persist recurring accounts, subjects, and versioned logical destinations.

    A destination is only a plan such as ``Documentos/Contas/Luz/AAAA/MM``.
    This adapter never creates or moves a Google Drive folder.
    """

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        try:
            self._owner_id = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id must be a valid UUID") from None

    def list_targets(self, kind: str) -> list[dict[str, Any]]:
        if kind not in {"account", "subject"}:
            raise ValueError("Tipo de cadastro inválido")
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """SELECT t.id,t.target_kind,t.name,t.category,t.active,t.revision,
                          d.folder_label,d.version AS destination_version,d.period_layout,
                          c.id,d.drive_base_folder_id
                   FROM docstore.document_targets t
                   LEFT JOIN docstore.document_target_destinations d
                     ON d.owner_id=t.owner_id AND d.target_id=t.id AND d.is_current
                   LEFT JOIN docstore.google_drive_connections c
                     ON c.owner_id=d.owner_id AND c.id=d.drive_connection_id
                    AND c.status='active'
                   WHERE t.owner_id=%s AND t.target_kind=%s
                   ORDER BY t.active DESC,lower(t.name),t.id""",
                (self._owner_id, kind),
            ).fetchall()
        return [_target_json(row) for row in rows]

    def is_ready(self) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            row = connection.execute(
                """SELECT to_regclass('docstore.document_targets') IS NOT NULL,
                          to_regclass('docstore.document_target_destinations') IS NOT NULL"""
            ).fetchone()
        return bool(row[0] and row[1])

    def create_target(
        self,
        kind: str,
        name: str,
        folder_label: str,
        category: str,
        *,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]:
        validate_document_target(kind, name, folder_label, category)
        now = _now()
        target_id, destination_id = str(uuid4()), str(uuid4())
        try:
            with self._database.owner_transaction(self._owner_id) as connection:
                self._lock_destinations(connection, [(category, folder_label)])
                self._check_destination_collision(
                    connection, category, folder_label, allow_shared_destination
                )
                connection.execute(
                    """INSERT INTO docstore.document_targets
                       (owner_id,id,target_kind,name,category,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        self._owner_id,
                        target_id,
                        kind,
                        name.strip(),
                        category,
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """INSERT INTO docstore.document_target_destinations
                       (owner_id,id,target_id,version,folder_label,period_layout,is_current,created_at)
                       VALUES (%s,%s,%s,1,%s,'YYYY/MM',TRUE,%s)""",
                    (
                        self._owner_id,
                        destination_id,
                        target_id,
                        folder_label.strip(),
                        now,
                    ),
                )
        except Exception as error:
            _raise_unique_name_conflict(error)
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
        validate_document_target(kind, name, folder_label, category)
        if expected_revision < 1:
            raise ValueError("A revisão esperada deve ser positiva")
        now = _now()
        try:
            with self._database.owner_transaction(self._owner_id) as connection:
                row = connection.execute(
                    """SELECT t.revision,t.category,d.version,d.folder_label
                       FROM docstore.document_targets t
                       LEFT JOIN docstore.document_target_destinations d
                         ON d.owner_id=t.owner_id AND d.target_id=t.id AND d.is_current
                       WHERE t.owner_id=%s AND t.id=%s AND t.target_kind=%s
                       FOR UPDATE OF t""",
                    (self._owner_id, target_id, kind),
                ).fetchone()
                if row is None:
                    raise RuleNotFound(target_id)
                current_revision = int(row[0])
                if current_revision != expected_revision:
                    raise RuleRevisionConflict(
                        f"A revisão atual é {current_revision}; recarregue o cadastro antes de salvar."
                    )
                current_category = str(row[1])
                current_version = int(row[2] or 0)
                current_folder = str(row[3] or "")
                if (
                    current_folder != folder_label.strip()
                    or current_category != category
                ):
                    self._lock_destinations(
                        connection,
                        [
                            (current_category, current_folder),
                            (category, folder_label),
                        ],
                    )
                    self._check_destination_collision(
                        connection,
                        category,
                        folder_label,
                        allow_shared_destination,
                        except_target_id=target_id,
                    )
                    connection.execute(
                        """UPDATE docstore.document_target_destinations
                           SET is_current=FALSE
                           WHERE owner_id=%s AND target_id=%s AND is_current""",
                        (self._owner_id, target_id),
                    )
                    connection.execute(
                        """INSERT INTO docstore.document_target_destinations
                           (owner_id,id,target_id,version,folder_label,period_layout,is_current,created_at)
                           VALUES (%s,%s,%s,%s,%s,'YYYY/MM',TRUE,%s)""",
                        (
                            self._owner_id,
                            str(uuid4()),
                            target_id,
                            current_version + 1,
                            folder_label.strip(),
                            now,
                        ),
                    )
                connection.execute(
                    """UPDATE docstore.document_targets
                       SET name=%s,category=%s,active=%s,revision=revision+1,updated_at=%s
                       WHERE owner_id=%s AND id=%s""",
                    (
                        name.strip(),
                        category,
                        active,
                        now,
                        self._owner_id,
                        target_id,
                    ),
                )
        except Exception as error:
            _raise_unique_name_conflict(error)
            raise
        return next(item for item in self.list_targets(kind) if item["id"] == target_id)

    def _check_destination_collision(
        self,
        connection: Any,
        category: str,
        folder_label: str,
        allow_shared: bool,
        *,
        except_target_id: str | None = None,
    ) -> None:
        query = """SELECT 1 FROM docstore.document_targets t
                   JOIN docstore.document_target_destinations d
                     ON d.owner_id=t.owner_id AND d.target_id=t.id AND d.is_current
                   WHERE t.owner_id=%s AND t.category=%s
                     AND lower(d.folder_label)=lower(%s)"""
        parameters: tuple[object, ...] = (
            self._owner_id,
            category,
            folder_label.strip(),
        )
        if except_target_id is not None:
            query += " AND t.id<>%s"
            parameters += (except_target_id,)
        if connection.execute(query, parameters).fetchone() and not allow_shared:
            raise ValueError(
                "Outra conta ou assunto usa essa pasta. Confirme explicitamente o compartilhamento para continuar."
            )

    def _lock_destinations(
        self, connection: Any, destinations: list[tuple[str, str]]
    ) -> None:
        lock_keys = sorted(
            {
                f"{self._owner_id}:{category.casefold()}:{folder.strip().casefold()}"
                for category, folder in destinations
                if folder.strip()
            }
        )
        for lock_key in lock_keys:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (lock_key,),
            )


def _target_json(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": row[0],
        "kind": row[1],
        "name": row[2],
        "category": row[3],
        "active": bool(row[4]),
        "revision": int(row[5]),
        "folder_label": row[6],
        "destination_version": row[7],
        "period_layout": row[8],
        "destination_sample": ["Documentos", row[3], row[6], "AAAA", "MM"],
        "drive_configured": bool(row[9] and row[10]),
    }


def _raise_unique_name_conflict(error: Exception) -> None:
    if getattr(error, "sqlstate", None) == "23505":
        raise ValueError("Já existe um cadastro com esse nome") from error


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


__all__ = ["PostgresDocumentTargetRepository"]
