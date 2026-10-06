"""Cópia explícita e verificável do acervo SQLite legado para outro SQLite."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .database import DocumentsDatabase, MigrationError
from .file_store import DocumentBlobStore
from .paths import resolve_documents_root

_TABLES_BY_VERSION: dict[int, tuple[str, ...]] = {
    1: (
        "document_blobs",
        "documents",
        "document_sources",
        "document_extractions",
        "extraction_attempts",
        "document_revisions",
        "document_decisions",
        "document_approvals",
        "jobs",
        "job_attempts",
        "audit_events",
    ),
    2: (
        "document_targets",
        "document_target_destinations",
        "document_rules",
        "document_rule_drafts",
        "document_rule_test_runs",
        "document_rule_versions",
    ),
    3: (
        "document_label_profiles",
        "document_label_profile_test_runs",
        "document_label_profile_versions",
    ),
    4: ("document_groups", "document_group_members"),
    5: ("google_connections", "drive_roots"),
}
_ALL_TABLES = tuple(table for tables in _TABLES_BY_VERSION.values() for table in tables)
_ALLOWED_TARGET_TABLES = {*_ALL_TABLES, "schema_migrations", "sqlite_sequence"}
_COPY_BATCH_SIZE = 500
_EMPTY_DIGEST = hashlib.sha256().hexdigest()


class DocumentDataMigrationError(RuntimeError):
    """A origem, o destino ou o acervo de blobs não permite uma cópia segura."""


@dataclass(frozen=True)
class DocumentDataMigrationReport:
    table_counts: dict[str, int]
    blob_count: int
    applied: bool
    already_copied: bool = False


def _readonly_connection(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _row_digest(connection: sqlite3.Connection, table: str) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    cursor = connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
    while rows := cursor.fetchmany(_COPY_BATCH_SIZE):
        for row in rows:
            encoded = json.dumps(
                tuple(row), ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
            count += 1
    return count, digest.hexdigest()


def _table_columns(connection: sqlite3.Connection, table: str) -> tuple[str, ...]:
    return tuple(
        str(row[1]) for row in connection.execute(f'PRAGMA table_info("{table}")')
    )


def _iter_blobs(connection: sqlite3.Connection) -> Iterator[sqlite3.Row]:
    yield from connection.execute(
        "SELECT id,sha256,size_bytes,detected_mime,storage_key,created_at "
        "FROM document_blobs ORDER BY id"
    )


def _validate_source(
    connection: sqlite3.Connection,
    database: DocumentsDatabase,
) -> tuple[tuple[str, ...], dict[str, tuple[int, str]]]:
    integrity = connection.execute("PRAGMA integrity_check").fetchone()
    if integrity is None or integrity[0] != "ok":
        raise DocumentDataMigrationError("O banco de origem falhou na verificação de integridade")

    try:
        versions = database.validate_migration_history(connection)
    except MigrationError as exc:
        raise DocumentDataMigrationError(
            "O histórico de migrações documentais da origem não pode ser validado"
        ) from exc
    if not versions:
        raise DocumentDataMigrationError("A origem ainda não tem schema documental migrado")

    required_tables = tuple(
        table
        for version, tables in _TABLES_BY_VERSION.items()
        if version <= max(versions)
        for table in tables
    )
    missing = sorted(set(required_tables) - _table_names(connection))
    if missing:
        raise DocumentDataMigrationError(
            "A origem não contém todas as tabelas documentais esperadas"
        )
    violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise DocumentDataMigrationError("A origem contém referências documentais inválidas")
    state = {table: (0, _EMPTY_DIGEST) for table in _ALL_TABLES}
    state.update({table: _row_digest(connection, table) for table in required_tables})
    return required_tables, state


def _check_target_shape(connection: sqlite3.Connection) -> None:
    unexpected = sorted(_table_names(connection) - _ALLOWED_TARGET_TABLES)
    if unexpected:
        raise DocumentDataMigrationError(
            "O destino contém tabelas fora do escopo documental; escolha um SQLite dedicado"
        )


def _target_state(
    connection: sqlite3.Connection,
    expected_schema: sqlite3.Connection,
    migration_catalog: DocumentsDatabase,
) -> tuple[dict[str, tuple[int, str]], bool]:
    _check_target_shape(connection)
    existing = _table_names(connection)
    if "schema_migrations" in existing:
        try:
            migration_catalog.validate_migration_history(connection)
        except MigrationError as exc:
            raise DocumentDataMigrationError(
                "O histórico documental do destino não pode ser validado"
            ) from exc

    result = {table: (0, _EMPTY_DIGEST) for table in _ALL_TABLES}
    has_document_data = False
    for table in _ALL_TABLES:
        if table not in existing:
            continue
        source_columns = _table_columns(expected_schema, table)
        target_columns = _table_columns(connection, table)
        if source_columns != target_columns:
            raise DocumentDataMigrationError(
                f"A estrutura documental de destino diverge na tabela {table}"
            )
        state = _row_digest(connection, table)
        result[table] = state
        has_document_data = has_document_data or state[0] > 0
    return result, has_document_data


def _copy_blobs(
    source_connection: sqlite3.Connection,
    source_store: DocumentBlobStore,
    target_store: DocumentBlobStore,
) -> int:
    count = 0
    for row in _iter_blobs(source_connection):
        key = str(row["storage_key"])
        sha256 = str(row["sha256"])
        size = int(row["size_bytes"])
        mime = str(row["detected_mime"])
        if not source_store.verify(key, sha256, size):
            raise DocumentDataMigrationError(
                "Um arquivo original da origem está ausente ou não corresponde ao hash registrado"
            )
        with source_store.open(key) as source:
            copied = target_store.put(source)
        if (
            copied.sha256 != sha256
            or copied.size_bytes != size
            or copied.detected_mime != mime
            or copied.storage_key != key
        ):
            raise DocumentDataMigrationError(
                "A cópia de um arquivo original diverge do registro documental"
            )
        count += 1
    return count


def _insert_rows(
    source_connection: sqlite3.Connection,
    target_connection: sqlite3.Connection,
    tables: tuple[str, ...],
    expected_state: dict[str, tuple[int, str]],
    expected_schema: sqlite3.Connection,
    migration_catalog: DocumentsDatabase,
) -> bool:
    target_connection.execute("BEGIN IMMEDIATE")
    try:
        existing_state, has_document_data = _target_state(
            target_connection, expected_schema, migration_catalog
        )
        if has_document_data:
            if existing_state == expected_state:
                target_connection.commit()
                return False
            raise DocumentDataMigrationError(
                "O destino mudou durante a operação; nenhuma linha foi inserida"
            )
        for table in tables:
            columns = _table_columns(source_connection, table)
            names = ",".join(f'"{column}"' for column in columns)
            placeholders = ",".join("?" for _ in columns)
            cursor = source_connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
            while rows := cursor.fetchmany(_COPY_BATCH_SIZE):
                target_connection.executemany(
                    f'INSERT INTO "{table}" ({names}) VALUES ({placeholders})',
                    [tuple(row) for row in rows],
                )
        violations = target_connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise DocumentDataMigrationError(
                "A cópia produziu referências documentais inválidas no destino"
            )
        final_state, _ = _target_state(
            target_connection, expected_schema, migration_catalog
        )
        if final_state != expected_state:
            raise DocumentDataMigrationError(
                "A reconciliação final diverge; a transação do destino foi revertida"
            )
        target_connection.commit()
        return True
    except Exception:
        target_connection.rollback()
        raise


def migrate_document_data(
    source_database_path: str | Path,
    target_database_path: str | Path,
    *,
    source_documents_root: str | Path | None = None,
    target_documents_root: str | Path | None = None,
    apply: bool = False,
) -> DocumentDataMigrationReport:
    """Planeja por padrão; `apply=True` copia e nunca altera/remova a origem.

    Informe caminhos explicitamente. A cópia inclui tabelas documentais e blobs
    verificados, mas exclui todas as tabelas financeiras do arquivo legado.
    """
    raw_source_path = Path(source_database_path).expanduser()
    raw_target_path = Path(target_database_path).expanduser()
    if raw_source_path.is_symlink() or raw_target_path.is_symlink():
        raise DocumentDataMigrationError("Origem e destino não podem ser links simbólicos")
    if raw_target_path.exists() and not raw_target_path.is_file():
        raise DocumentDataMigrationError("O destino precisa ser um arquivo SQLite")
    source_path = raw_source_path.resolve(strict=True)
    target_path = raw_target_path.resolve()
    if source_path == target_path:
        raise DocumentDataMigrationError("Origem e destino precisam ser arquivos diferentes")
    if target_path.exists() and source_path.samefile(target_path):
        raise DocumentDataMigrationError("Origem e destino precisam ser arquivos diferentes")
    if not source_path.is_file():
        raise DocumentDataMigrationError("A origem precisa ser um arquivo SQLite existente")

    source_root = resolve_documents_root(source_path, source_documents_root)
    target_root = resolve_documents_root(target_path, target_documents_root)
    if source_root == target_root:
        raise DocumentDataMigrationError("As bibliotecas de blobs precisam ser diferentes")
    source_store = DocumentBlobStore(source_root)
    target_store = DocumentBlobStore(target_root)
    source_database = DocumentsDatabase(source_path)

    with TemporaryDirectory(prefix="fi-document-migration-check-") as temp_dir:
        reference_database = DocumentsDatabase(Path(temp_dir) / "reference.sqlite3")
        reference_database.apply_migrations()
        with closing(reference_database.connect()) as reference_connection, closing(
            _readonly_connection(source_path)
        ) as source_connection:
            source_connection.execute("BEGIN")
            tables, source_state = _validate_source(source_connection, source_database)
            for table in tables:
                if _table_columns(source_connection, table) != _table_columns(
                    reference_connection, table
                ):
                    raise DocumentDataMigrationError(
                        f"A estrutura documental da origem diverge na tabela {table}"
                    )

            counts = {table: source_state[table][0] for table in _ALL_TABLES}
            blob_count = 0
            if "document_blobs" in tables:
                for row in _iter_blobs(source_connection):
                    key = str(row["storage_key"])
                    if not source_store.verify(key, str(row["sha256"]), int(row["size_bytes"])):
                        raise DocumentDataMigrationError(
                            "Um arquivo original da origem está ausente ou não corresponde ao hash registrado"
                        )
                    blob_count += 1

            destination_exists = target_path.is_file() and target_path.stat().st_size > 0
            if destination_exists:
                with closing(_readonly_connection(target_path)) as target_connection:
                    target_state, has_target_data = _target_state(
                        target_connection, reference_connection, reference_database
                    )
                    source_matches_target = all(
                        target_state[table] == source_state[table]
                        for table in _ALL_TABLES
                    )
                    if has_target_data and not source_matches_target:
                        raise DocumentDataMigrationError(
                            "O destino já contém dados diferentes; nenhuma linha foi alterada"
                        )
                    if source_matches_target and has_target_data:
                        for row in _iter_blobs(source_connection):
                            target_key = target_root / str(row["storage_key"])
                            if target_key.exists() or target_key.is_symlink():
                                if not target_store.verify(
                                    str(row["storage_key"]),
                                    str(row["sha256"]),
                                    int(row["size_bytes"]),
                                ):
                                    raise DocumentDataMigrationError(
                                        "Um arquivo do destino não corresponde ao hash esperado"
                                    )
                            else:
                                source_matches_target = False
                                break
                        if source_matches_target:
                            return DocumentDataMigrationReport(
                                counts, blob_count, applied=False, already_copied=True
                            )

            if not apply:
                return DocumentDataMigrationReport(counts, blob_count, applied=False)

            target_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if target_path.exists() and target_path.stat().st_size == 0:
                target_path.unlink()
            if not target_path.exists():
                target_path.touch(mode=0o600)
            target_database = DocumentsDatabase(target_path)
            target_database.apply_migrations()
            blob_count = _copy_blobs(source_connection, source_store, target_store)
            with closing(target_database.connect()) as target_connection:
                copied = _insert_rows(
                    source_connection,
                    target_connection,
                    tables,
                    source_state,
                    reference_connection,
                    reference_database,
                )
            return DocumentDataMigrationReport(
                counts,
                blob_count,
                applied=copied,
                already_copied=not copied,
            )


__all__ = [
    "DocumentDataMigrationError",
    "DocumentDataMigrationReport",
    "migrate_document_data",
]
