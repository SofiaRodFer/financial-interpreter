from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from financial_interpreter.infrastructure.postgres.migrations import (
    PostgresMigrationError,
    PostgresSchemaMigrator,
    load_migrations,
    validate_migration_dsn,
)

_DSN = (
    "postgresql://migrator:synthetic@db.example.test:5432/postgres?sslmode=verify-full"
)


@dataclass
class DatabaseState:
    schema_exists: bool = False
    history_exists: bool = False
    applied: dict[int, tuple[str, str]] = field(default_factory=dict)


class Cursor:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows or []

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class FakeConnection:
    def __init__(self, state: DatabaseState):
        self.state = state
        self.closed = False
        self.statements: list[str] = []
        self.transaction_count = 0

    def execute(self, query: str, params: tuple[Any, ...] | None = None):
        self.statements.append(query)
        if query.startswith("SELECT pg_advisory_"):
            return Cursor((True,))
        if query == "SELECT to_regnamespace(%s)":
            return Cursor(("docstore" if self.state.schema_exists else None,))
        if query == "SELECT to_regclass(%s)":
            return Cursor(
                ("docstore.schema_migrations" if self.state.history_exists else None,)
            )
        if query.startswith("SELECT version, name, sha256"):
            rows = [
                (version, name, checksum)
                for version, (name, checksum) in sorted(self.state.applied.items())
            ]
            return Cursor(rows=rows)
        if query.startswith("INSERT INTO docstore.schema_migrations"):
            version, name, checksum = params
            self.state.applied[version] = (name, checksum)
            return Cursor()
        if "FORCE_ERROR" in query:
            raise RuntimeError("synthetic SQL failure")
        if "CREATE SCHEMA IF NOT EXISTS docstore" in query:
            self.state.schema_exists = True
        if "CREATE TABLE IF NOT EXISTS docstore.schema_migrations" in query:
            self.state.history_exists = True
        return Cursor()

    def close(self):
        self.closed = True

    @contextmanager
    def transaction(self):
        self.transaction_count += 1
        before = (
            self.state.schema_exists,
            self.state.history_exists,
            dict(self.state.applied),
        )
        try:
            yield
        except Exception:
            self.state.schema_exists, self.state.history_exists, self.state.applied = (
                before
            )
            raise


def _migration_root(tmp_path: Path, count: int = 2) -> Path:
    root = tmp_path / "documents"
    root.mkdir()
    for version in range(1, count + 1):
        statement = (
            "FORCE_ERROR;" if version == count and count == 3 else f"SELECT {version};"
        )
        (root / f"{version:04d}_migration_{version}.sql").write_text(
            "-- Synthetic test migration\n"
            "BEGIN;\n"
            "CREATE SCHEMA IF NOT EXISTS docstore;\n"
            "CREATE TABLE IF NOT EXISTS docstore.schema_migrations (version integer);\n"
            f"{statement}\n"
            "COMMIT;\n",
            encoding="utf-8",
        )
    return root


def test_bundled_migrations_are_contiguous_and_use_explicit_transactions():
    documents = load_migrations("documents")
    finance = load_migrations("finance")

    assert tuple(item.version for item in documents) == tuple(range(1, 9))
    assert tuple(item.version for item in finance) == (1, 2, 3)
    assert all(
        "BEGIN;" in item.sql and "COMMIT;" in item.sql for item in documents + finance
    )


def test_preview_is_read_only_and_apply_records_checksums_idempotently(tmp_path):
    state = DatabaseState()
    connections: list[FakeConnection] = []

    def connect(_dsn):
        connection = FakeConnection(state)
        connections.append(connection)
        return connection

    migrator = PostgresSchemaMigrator(connect=connect, root=_migration_root(tmp_path))
    preview = migrator.run("documents", _DSN)
    assert preview.applied_versions == ()
    assert len(preview.pending_names) == 2
    assert state.schema_exists is False

    applied = migrator.run("documents", _DSN, apply=True)
    assert applied.applied_versions == (1, 2)
    assert applied.pending_names == ()
    assert tuple(state.applied) == (1, 2)
    assert all(connection.closed for connection in connections)
    assert connections[1].transaction_count == 1
    assert any(
        "pg_advisory_xact_lock" in statement for statement in connections[1].statements
    )

    repeated = migrator.run("documents", _DSN, apply=True)
    assert repeated.changed is False
    assert repeated.applied_versions == ()


def test_existing_schema_without_history_fails_closed(tmp_path):
    state = DatabaseState(schema_exists=True, history_exists=False)
    migrator = PostgresSchemaMigrator(
        connect=lambda _dsn: FakeConnection(state), root=_migration_root(tmp_path)
    )

    with pytest.raises(PostgresMigrationError, match="sem histórico"):
        migrator.run("documents", _DSN, apply=True)


def test_existing_schema_with_empty_history_fails_closed(tmp_path):
    state = DatabaseState(schema_exists=True, history_exists=True)
    migrator = PostgresSchemaMigrator(
        connect=lambda _dsn: FakeConnection(state), root=_migration_root(tmp_path)
    )

    with pytest.raises(PostgresMigrationError, match="histórico vazio"):
        migrator.run("documents", _DSN, apply=True)


def test_failed_migration_batch_rolls_back_schema_and_history_changes(tmp_path):
    state = DatabaseState()
    migrator = PostgresSchemaMigrator(
        connect=lambda _dsn: FakeConnection(state),
        root=_migration_root(tmp_path, count=3),
    )

    with pytest.raises(PostgresMigrationError, match="foi revertida"):
        migrator.run("documents", _DSN, apply=True)
    assert tuple(state.applied) == ()
    assert state.schema_exists is False
    assert state.history_exists is False


def test_history_checksum_mismatch_stops_before_applying_new_migrations(tmp_path):
    root = _migration_root(tmp_path, count=2)
    state = DatabaseState(
        schema_exists=True,
        history_exists=True,
        applied={1: ("0001_migration_1", "0" * 64)},
    )
    migrator = PostgresSchemaMigrator(
        connect=lambda _dsn: FakeConnection(state), root=root
    )

    with pytest.raises(PostgresMigrationError, match="Checksum divergente"):
        migrator.run("documents", _DSN, apply=True)
    assert tuple(state.applied) == (1,)


def test_migration_dsn_requires_tls_and_rejects_plaintext():
    validate_migration_dsn(_DSN)
    with pytest.raises(PostgresMigrationError, match="verify-full"):
        validate_migration_dsn(
            "postgresql://migrator:synthetic@db.example.test:5432/postgres"
        )
