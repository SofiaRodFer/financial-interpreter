"""Composição explícita dos adaptadores locais do subsistema documental."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from financial_interpreter.bootstrap.settings import Settings

from .database import DocumentsDatabase
from .file_store import (
    DEFAULT_MAX_BYTES,
    DocumentBlobStore,
    DocumentBlobStorePort,
)
from .job_store import JobStore
from .paths import resolve_documents_root


@dataclass(frozen=True)
class DocumentInfrastructure:
    """Serviços de persistência prontos para injeção, sem inicialização implícita.

    Construir este objeto não abre o banco, não aplica migrações, não cria a
    biblioteca e não inicia um worker. ``initialize_schema`` é a única chamada
    desta fachada que altera o banco.
    """

    database: DocumentsDatabase
    blobs: DocumentBlobStorePort
    jobs: JobStore

    @property
    def documents_root(self) -> Path | None:
        root = getattr(self.blobs, "root", None)
        return root if isinstance(root, Path) else None

    def initialize_schema(self) -> list[int]:
        """Aplica explicitamente as migrações documentais pendentes."""
        return self.database.apply_migrations()


def build_document_infrastructure(
    settings: Settings,
    *,
    migration_directory: str | Path | None = None,
    max_file_bytes: int = DEFAULT_MAX_BYTES,
    blob_store: DocumentBlobStorePort | None = None,
) -> DocumentInfrastructure:
    """Monta adaptadores sem persistir nada; SQLite no disco segue como padrão."""
    database_path = getattr(settings, "documents_database_path", None) or settings.database_path
    database = DocumentsDatabase(
        database_path,
        migration_directory=migration_directory,
    )
    if blob_store is None:
        root = resolve_documents_root(database_path, settings.documents_root)
        blob_store = DocumentBlobStore(root, max_bytes=max_file_bytes)
    jobs = JobStore(database)
    return DocumentInfrastructure(database=database, blobs=blob_store, jobs=jobs)


__all__ = ["DocumentInfrastructure", "build_document_infrastructure"]
