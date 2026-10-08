"""Explicit, checksum-verified PostgreSQL migrations for hosted domains."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import parse_qs, urlsplit

PostgresDomain = Literal["documents", "finance"]

_DOMAIN_SCHEMAS: dict[PostgresDomain, str] = {
    "documents": "docstore",
    "finance": "finance",
}
_MIGRATION_NAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


class PostgresMigrationError(RuntimeError):
    """A migration plan is inconsistent or a migration failed safely."""


class MigrationConnection(Protocol):
    def execute(self, query: str, params: tuple[Any, ...] | None = None) -> Any: ...

    def close(self) -> None: ...

    def transaction(self) -> AbstractContextManager[Any]: ...


@dataclass(frozen=True)
class PostgresMigration:
    version: int
    name: str
    sha256: str
    sql: str


@dataclass(frozen=True)
class PostgresMigrationResult:
    domain: PostgresDomain
    applied_versions: tuple[int, ...]
    pending_names: tuple[str, ...]
    changed: bool


def load_migrations(
    domain: PostgresDomain, *, root: Path | None = None
) -> tuple[PostgresMigration, ...]:
    if domain not in _DOMAIN_SCHEMAS:
        raise PostgresMigrationError("Domínio PostgreSQL desconhecido")
    directory = root or Path(__file__).with_name(domain)
    files = sorted(directory.glob("*.sql"))
    migrations: list[PostgresMigration] = []
    for path in files:
        match = _MIGRATION_NAME.fullmatch(path.name)
        if match is None:
            raise PostgresMigrationError(
                f"Arquivo de migração com nome inválido: {path.name}"
            )
        raw = path.read_bytes()
        migrations.append(
            PostgresMigration(
                version=int(match.group(1)),
                name=path.stem,
                sha256=hashlib.sha256(raw).hexdigest(),
                sql=raw.decode("utf-8"),
            )
        )
    versions = tuple(migration.version for migration in migrations)
    if not migrations or versions != tuple(range(1, len(migrations) + 1)):
        raise PostgresMigrationError(
            f"Sequência de migrações incompleta para o domínio {domain}"
        )
    return tuple(migrations)


def validate_migration_dsn(dsn: str) -> None:
    try:
        parsed = urlsplit(dsn)
        ssl_modes = parse_qs(parsed.query).get("sslmode", [])
        valid = (
            parsed.scheme in {"postgres", "postgresql"}
            and bool(parsed.hostname)
            and bool(parsed.username)
            and bool(parsed.password)
            and parsed.path not in {"", "/"}
            and parsed.port is not None
            and not parsed.fragment
            and ssl_modes == ["verify-full"]
        )
    except ValueError:
        valid = False
    if not valid:
        raise PostgresMigrationError(
            "DSN de migração inválida; use PostgreSQL com TLS verify-full"
        )


class PostgresSchemaMigrator:
    """Plan/apply one isolated schema using a dedicated migration credential."""

    def __init__(
        self,
        *,
        connect: Callable[[str], MigrationConnection] | None = None,
        root: Path | None = None,
    ) -> None:
        self._connect = connect or _connect_postgres
        self._root = root

    def run(
        self, domain: PostgresDomain, dsn: str, *, apply: bool = False
    ) -> PostgresMigrationResult:
        validate_migration_dsn(dsn)
        migrations = load_migrations(domain, root=self._root)
        schema = _DOMAIN_SCHEMAS[domain]
        lock_id = _lock_id(schema)
        connection = self._connect(dsn)
        applied_versions: list[int] = []
        try:
            with connection.transaction():
                # Transaction-level locks remain pinned when Supabase uses a
                # transaction pooler and serialize the full migration batch.
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))
                applied = _read_applied(connection, schema)
                pending = pending_migrations(migrations, applied)
                if not apply or not pending:
                    return PostgresMigrationResult(
                        domain,
                        (),
                        tuple(migration.name for migration in pending),
                        False,
                    )

                for migration in pending:
                    sql = _remove_transaction_markers(migration.sql, migration.name)
                    try:
                        connection.execute(sql)
                        connection.execute(
                            f"INSERT INTO {schema}.schema_migrations"
                            " (version, name, sha256) VALUES (%s, %s, %s)",
                            (migration.version, migration.name, migration.sha256),
                        )
                    except Exception:  # noqa: BLE001 - redact provider and credential details.
                        raise PostgresMigrationError(
                            f"Migração {migration.name} falhou; a rodada foi revertida"
                        ) from None
                    applied_versions.append(migration.version)
            return PostgresMigrationResult(
                domain,
                tuple(applied_versions),
                (),
                bool(applied_versions),
            )
        except PostgresMigrationError:
            raise
        except Exception:  # noqa: BLE001 - redact provider and credential details.
            raise PostgresMigrationError(
                "Não foi possível consultar ou aplicar as migrações PostgreSQL"
            ) from None
        finally:
            connection.close()


def _read_applied(
    connection: MigrationConnection, schema: str
) -> dict[int, tuple[str, str]]:
    namespace = connection.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[
        0
    ]
    if namespace is None:
        return {}
    relation = connection.execute(
        "SELECT to_regclass(%s)", (f"{schema}.schema_migrations",)
    ).fetchone()[0]
    if relation is None:
        raise PostgresMigrationError(
            f"O schema {schema} existe sem histórico; a migração foi interrompida"
        )
    rows = connection.execute(
        f"SELECT version, name, sha256 FROM {schema}.schema_migrations ORDER BY version"
    ).fetchall()
    if not rows:
        raise PostgresMigrationError(
            f"O schema {schema} tem histórico vazio; a migração foi interrompida"
        )
    return {
        int(version): (str(name), str(checksum).strip())
        for version, name, checksum in rows
    }


def pending_migrations(
    migrations: tuple[PostgresMigration, ...],
    applied: dict[int, tuple[str, str]],
) -> tuple[PostgresMigration, ...]:
    versions = tuple(sorted(applied))
    if versions != tuple(range(1, len(versions) + 1)):
        raise PostgresMigrationError("Histórico de migrações tem lacunas")
    by_version = {migration.version: migration for migration in migrations}
    if versions and versions[-1] not in by_version:
        raise PostgresMigrationError("O banco contém migrações mais novas que o código")
    # Early hosted setup stored full filenames; newer runs stored stems.
    # Accept only those two exact spellings, retaining strict checksum checks.
    for version, (name, checksum) in applied.items():
        migration = by_version.get(version)
        if migration is None or name not in {migration.name, migration.name + ".sql"} or migration.sha256 != checksum:
            raise PostgresMigrationError(
                f"Checksum divergente na migração PostgreSQL {version:04d}"
            )
    return tuple(
        migration for migration in migrations if migration.version not in applied
    )


def _remove_transaction_markers(sql: str, name: str) -> str:
    lines = sql.splitlines()
    starts = [
        index for index, line in enumerate(lines) if line.strip().upper() == "BEGIN;"
    ]
    ends = [
        index for index, line in enumerate(lines) if line.strip().upper() == "COMMIT;"
    ]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise PostgresMigrationError(
            f"Migração {name} precisa ter BEGIN/COMMIT explícitos"
        )
    del lines[ends[0]]
    del lines[starts[0]]
    return "\n".join(lines)


def _lock_id(schema: str) -> int:
    digest = hashlib.sha256(f"financial-interpreter:{schema}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _connect_postgres(dsn: str) -> MigrationConnection:
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - installation extra
        raise PostgresMigrationError(
            "PostgreSQL support is optional; install financial-interpreter[postgres]"
        ) from exc
    try:
        return psycopg.connect(dsn, connect_timeout=5)
    except psycopg.Error:
        raise PostgresMigrationError(
            "Conexão de migração PostgreSQL falhou; credenciais foram omitidas"
        ) from None


__all__ = [
    "PostgresMigrationError",
    "PostgresMigrationResult",
    "PostgresSchemaMigrator",
    "load_migrations",
    "pending_migrations",
    "validate_migration_dsn",
]
