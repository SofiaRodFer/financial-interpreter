"""Resolve owner-configured Drive roots and OAuth credentials for move plans."""

from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from ...connectors.google_drive_hosted import GoogleDriveHostedClientFactory
from ...infrastructure.oci_vault import VaultSecretReader
from ...modules.documents.drive_move_service import (
    DriveMovePlanningError,
    ResolvedDriveMoveTarget,
)
from .session import PostgresDatabase


class HostedDriveClientFactory(Protocol):
    def create(
        self,
        token_json: str,
        *,
        expected_email: str,
        expected_subject_id: str,
    ) -> Any: ...


class PostgresDriveMoveConnectionProvider:
    """Read the target mapping through RLS, then resolve its Vault OAuth grant."""

    def __init__(
        self,
        database: PostgresDatabase,
        secrets: VaultSecretReader,
        clients: HostedDriveClientFactory | None = None,
    ) -> None:
        self._database = database
        self._secrets = secrets
        self._clients = clients or GoogleDriveHostedClientFactory()

    def resolve(self, owner_id: UUID, target_id: str) -> ResolvedDriveMoveTarget:
        try:
            authenticated_owner = UUID(str(owner_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("owner_id precisa ser um UUID válido") from None

        with self._database.owner_transaction(authenticated_owner) as connection:
            row = connection.execute(
                """SELECT c.id,c.google_email,c.google_subject_id,c.vault_secret_ocid,
                          d.drive_base_folder_id,t.id,t.category,d.folder_label,
                          d.period_layout
                   FROM docstore.document_targets t
                   JOIN docstore.document_target_destinations d
                     ON d.owner_id=t.owner_id AND d.target_id=t.id AND d.is_current
                   JOIN docstore.google_drive_connections c
                     ON c.owner_id=d.owner_id AND c.id=d.drive_connection_id
                    AND c.status='active'
                   WHERE t.owner_id=%s AND t.id=%s AND t.active
                     AND d.drive_connection_id IS NOT NULL
                     AND d.drive_base_folder_id IS NOT NULL""",
                (authenticated_owner, target_id),
            ).fetchone()

        if row is None:
            raise DriveMovePlanningError(
                "Este destino ainda não tem uma conexão Drive hospedada ativa"
            )

        (
            connection_id,
            email,
            subject_id,
            secret_ocid,
            root_folder_id,
            resolved_target_id,
            category,
            folder_label,
            period_layout,
        ) = row
        try:
            token_json = self._secrets.get(secret_ocid)
            drive_resource = self._clients.create(
                token_json,
                expected_email=email,
                expected_subject_id=subject_id,
            )
            return ResolvedDriveMoveTarget(
                target_id=resolved_target_id,
                category=category,
                folder_label=folder_label,
                period_layout=period_layout,
                connection_id=connection_id,
                root_folder_id=root_folder_id,
                drive_resource=drive_resource,
            )
        except DriveMovePlanningError:
            raise
        except Exception:  # noqa: BLE001 - do not expose Vault or Google SDK details.
            # Do not propagate Vault or Google SDK messages into HTTP responses.
            raise RuntimeError(
                "Não foi possível validar a conexão Drive hospedada"
            ) from None


__all__ = ["PostgresDriveMoveConnectionProvider"]
