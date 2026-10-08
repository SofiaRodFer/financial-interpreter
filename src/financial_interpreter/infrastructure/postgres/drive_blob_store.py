"""Resolve an owner's hosted Drive blob store only when bytes are needed."""

from __future__ import annotations

from collections.abc import Callable
from typing import BinaryIO, Protocol
from uuid import UUID

from ...connectors.google_drive_blob_store import GoogleDriveBlobStore
from ...connectors.google_drive_hosted import GoogleDriveHostedClientFactory
from ...infrastructure.file_store import (
    BlobReference,
    BlobStoreError,
    DocumentBlobStorePort,
)
from ...infrastructure.oci_vault import VaultSecretReader
from ...modules.authentication import AuthenticatedPrincipal
from .session import PostgresDatabase


class HostedDriveClientFactory(Protocol):
    def create(
        self,
        token_json: str,
        *,
        expected_email: str,
        expected_subject_id: str,
    ) -> object: ...


class DriveBlobStoreBuilder(Protocol):
    def __call__(
        self, drive_resource: object, root_folder_id: str
    ) -> DocumentBlobStorePort: ...


class PostgresDriveBlobStoreFactory:
    """Build a Drive adapter from one RLS-scoped connection and Vault grant."""

    def __init__(
        self,
        database: PostgresDatabase,
        secrets: VaultSecretReader,
        clients: HostedDriveClientFactory | None = None,
        blob_store_builder: DriveBlobStoreBuilder = GoogleDriveBlobStore,
    ) -> None:
        self._database = database
        self._secrets = secrets
        self._clients = clients or GoogleDriveHostedClientFactory()
        self._blob_store_builder = blob_store_builder

    def for_principal(self, principal: AuthenticatedPrincipal) -> DocumentBlobStorePort:
        try:
            owner_id = UUID(str(principal.owner_id))
        except (AttributeError, TypeError, ValueError):
            raise BlobStoreError(
                "A identidade autenticada do documento é inválida"
            ) from None

        return _LazyOwnerDriveBlobStore(lambda: self._resolve(owner_id))

    def _resolve(self, owner_id: UUID) -> DocumentBlobStorePort:
        with self._database.owner_transaction(owner_id) as connection:
            rows = connection.execute(
                """SELECT google_email,google_subject_id,vault_secret_ocid,
                          intake_root_folder_id
                   FROM docstore.google_drive_connections
                   WHERE owner_id=%s AND status='active'
                     AND intake_root_folder_id IS NOT NULL
                   ORDER BY id
                   LIMIT 2""",
                (owner_id,),
            ).fetchall()

        if not rows:
            raise BlobStoreError(
                "Configure uma conexão Drive e uma pasta de entrada antes de acessar os arquivos"
            )
        if len(rows) != 1:
            raise BlobStoreError(
                "Há mais de uma pasta de entrada Drive ativa; escolha uma única conexão"
            )

        email, subject_id, secret_ocid, root_folder_id = rows[0]
        try:
            token_json = self._secrets.get(secret_ocid)
            drive_resource = self._clients.create(
                token_json,
                expected_email=email,
                expected_subject_id=subject_id,
            )
            return self._blob_store_builder(drive_resource, root_folder_id)
        except BlobStoreError:
            raise
        except Exception:  # noqa: BLE001 - provider details and credentials stay private.
            raise BlobStoreError(
                "Não foi possível preparar o armazenamento documental no Drive"
            ) from None


class _LazyOwnerDriveBlobStore:
    """Resolve once per request, keeping metadata-only calls independent of OAuth."""

    def __init__(self, resolver: Callable[[], DocumentBlobStorePort]) -> None:
        self._resolver = resolver
        self._store: DocumentBlobStorePort | None = None

    def _get_store(self) -> DocumentBlobStorePort:
        if self._store is None:
            self._store = self._resolver()
        return self._store

    def put(self, source: BinaryIO) -> BlobReference:
        return self._get_store().put(source)

    def open_verified(
        self, storage_key: str, expected_sha256: str, expected_size: int
    ) -> BinaryIO:
        return self._get_store().open_verified(
            storage_key, expected_sha256, expected_size
        )


__all__ = ["PostgresDriveBlobStoreFactory"]
