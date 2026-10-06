"""Conexões e migrações aditivas do subsistema documental.

O schema financeiro existente ainda não tem um histórico de migrações
numerado. ``schema_migrations`` registra apenas os arquivos aplicados por
este subsistema; não declara nem converte o schema financeiro legado.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

_MIGRATION_NAME = re.compile(r"^(?P<version>[0-9]{4})_[a-z0-9_]+\.sql$")
_BUSY_TIMEOUT_MS = 5_000


class MigrationError(RuntimeError):
    """A migração documental está ausente, foi alterada ou falhou."""


class MigrationChecksumError(MigrationError):
    """Uma migração aplicada não corresponde mais aos seus bytes originais."""


def _statements(script: str) -> Iterator[str]:
    """Divide SQL por instruções completas, sem quebrar literais com ponto-e-vírgula."""
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statement = pending.strip()
            if statement:
                yield statement
            pending = ""
    if pending.strip():
        raise MigrationError("O arquivo SQL termina com uma instrução incompleta")


def create_sqlite_backup(database_path: str | Path) -> Path | None:
    """Cria um snapshot consistente antes de alterar um banco existente.

    O backup usa a API SQLite para incluir dados confirmados em WAL. Retorna
    None para um banco inexistente ou vazio que ainda será inicializado.
    """
    source_path = Path(database_path)
    if not source_path.is_file() or source_path.stat().st_size == 0:
        return None

    backup_dir = (
        source_path.parent.parent / "backups"
        if source_path.parent.name == "data"
        else source_path.parent / "backups"
    )
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup_dir.chmod(0o700)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    with NamedTemporaryFile(
        prefix=f"documents-migration-{timestamp}-",
        suffix=".sqlite3",
        dir=backup_dir,
        delete=False,
    ) as handle:
        backup_path = Path(handle.name)
    backup_path.chmod(0o600)

    try:
        with closing(
            sqlite3.connect(source_path, timeout=_BUSY_TIMEOUT_MS / 1000)
        ) as source, closing(
            sqlite3.connect(backup_path, timeout=_BUSY_TIMEOUT_MS / 1000)
        ) as destination:
            source.backup(destination)
            result = destination.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise sqlite3.DatabaseError("O backup SQLite falhou na verificação de integridade")
        backup_path.chmod(0o600)
        return backup_path.resolve()
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise


class DocumentsDatabase:
    """Acesso explícito ao SQLite local com FKs e migrações por checksum."""

    def __init__(
        self,
        database_path: str | Path,
        migration_directory: str | Path | None = None,
    ) -> None:
        self.path = Path(database_path).expanduser().resolve()
        self.migration_directory = (
            Path(migration_directory).resolve()
            if migration_directory is not None
            else Path(__file__).resolve().parent / "migrations"
        )

    def connect(self) -> sqlite3.Connection:
        """Abre uma conexão e configura as garantias por conexão."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = sqlite3.connect(
            self.path,
            timeout=_BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        return connection

    def migration_files(self) -> list[tuple[int, Path, bytes]]:
        """Carrega uma sequência crescente, sem nomes/versões duplicados."""
        if not self.migration_directory.is_dir():
            raise MigrationError(f"Diretório de migrações ausente: {self.migration_directory}")

        entries: list[tuple[int, Path, bytes]] = []
        seen_versions: set[int] = set()
        for path in sorted(self.migration_directory.glob("*.sql")):
            match = _MIGRATION_NAME.fullmatch(path.name)
            if match is None:
                raise MigrationError(f"Nome de migração inválido: {path.name}")
            version = int(match.group("version"))
            if version in seen_versions:
                raise MigrationError(f"Versão de migração duplicada: {version}")
            seen_versions.add(version)
            entries.append((version, path, path.read_bytes()))
        if not entries:
            raise MigrationError("Nenhum arquivo de migração foi encontrado")
        return entries

    def _applied(self, connection: sqlite3.Connection) -> dict[int, tuple[str, str]]:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if table is None:
            return {}
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(schema_migrations)").fetchall()
        }
        if not {"version", "name", "sha256", "applied_at"}.issubset(columns):
            raise MigrationError("A tabela schema_migrations tem uma estrutura desconhecida")
        rows = connection.execute(
            "SELECT version, name, sha256, applied_at FROM schema_migrations ORDER BY version"
        ).fetchall()
        applied: dict[int, tuple[str, str]] = {}
        for row in rows:
            version = int(row["version"])
            if version in applied:
                raise MigrationError(f"Histórico contém a versão duplicada {version}")
            applied[version] = (str(row["name"]), str(row["sha256"]))
        return applied

    def validate_migration_history(self, connection: sqlite3.Connection) -> list[int]:
        """Confere checksums e versões sem modificar o banco informado."""
        migrations = self.migration_files()
        expected = {
            version: (path.name, hashlib.sha256(contents).hexdigest())
            for version, path, contents in migrations
        }
        applied = self._applied(connection)
        for version, recorded in applied.items():
            if version not in expected:
                raise MigrationError(
                    f"O banco tem migração documental sem arquivo correspondente: {version}"
                )
            if recorded != expected[version]:
                raise MigrationChecksumError(
                    f"A migração aplicada {version} não corresponde ao arquivo"
                )
        applied_versions = sorted(applied)
        if applied_versions != list(range(1, len(applied_versions) + 1)):
            raise MigrationError("O histórico documental contém um salto de versão")
        return applied_versions

    def apply_migrations(self) -> list[int]:
        """Aplica pendências transacionalmente depois de validar o baseline.

        A função é intencionalmente explícita; import e construção do objeto
        nunca a chamam. Backups anteriores permanecem disponíveis se falhar.
        """
        # A conexão cria o arquivo SQLite apenas se ele ainda não existir. Se
        # houver schema financeiro legado, sua existência permanece intacta.
        with closing(self.connect()) as initial_connection:
            self.validate_migration_history(initial_connection)
            applied = self._applied(initial_connection)
        migrations = self.migration_files()
        pending = [entry for entry in migrations if entry[0] not in applied]
        if not pending:
            return []

        create_sqlite_backup(self.path)
        applied_now: list[int] = []
        with closing(self.connect()) as connection:
            connection.execute("BEGIN EXCLUSIVE")
            try:
                # Outro processo pode ter aplicado uma versão entre a consulta
                # inicial e a aquisição do lock exclusivo.
                applied = self._applied(connection)
                self.validate_migration_history(connection)
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        name TEXT NOT NULL UNIQUE,
                        sha256 TEXT NOT NULL,
                        applied_at TEXT NOT NULL
                    )
                    """
                )
                for version, path, contents in migrations:
                    checksum = hashlib.sha256(contents).hexdigest()
                    recorded = applied.get(version)
                    if recorded is not None:
                        if recorded != (path.name, checksum):
                            raise MigrationChecksumError(
                                f"A migração aplicada {version} não corresponde ao arquivo"
                            )
                        continue
                    for statement in _statements(contents.decode("utf-8")):
                        connection.execute(statement)
                    connection.execute(
                        """
                        INSERT INTO schema_migrations(version,name,sha256,applied_at)
                        VALUES(?,?,?,?)
                        """,
                        (
                            version,
                            path.name,
                            checksum,
                            datetime.now(UTC).isoformat(timespec="seconds"),
                        ),
                    )
                    applied_now.append(version)
                violations = connection.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise MigrationError("A migração produziu violações de chave estrangeira")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return applied_now


__all__ = [
    "DocumentsDatabase",
    "MigrationChecksumError",
    "MigrationError",
    "create_sqlite_backup",
]
