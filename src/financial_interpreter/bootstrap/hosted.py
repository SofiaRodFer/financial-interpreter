"""Assemble the hosted API from runtime credentials; no local store or Keychain."""

from __future__ import annotations

import os
from dataclasses import dataclass

from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.modules.finance.category_catalog import load_category_catalog

from ..connectors.pluggy_api import PluggyApiConnector
from ..infrastructure.oci_object_storage import OciObjectStorageStagingStore
from ..infrastructure.oci_vault import OciVaultSecretReader
from ..infrastructure.postgres.document_classification_factory import (
    PostgresDocumentClassificationServiceFactory,
)
from ..infrastructure.postgres.document_group_factory import (
    PostgresDocumentGroupServiceFactory,
)
from ..infrastructure.postgres.document_intake_service_factory import (
    PostgresDocumentIntakeServiceFactory,
)
from ..infrastructure.postgres.document_read_factory import (
    PostgresDocumentReadServiceFactory,
)
from ..infrastructure.postgres.document_target_factory import (
    PostgresDocumentTargetServiceFactory,
)
from ..infrastructure.postgres.drive_move_connections import (
    PostgresDriveMoveConnectionProvider,
)
from ..infrastructure.postgres.drive_move_service_factory import (
    PostgresDriveMovePlanServiceFactory,
)
from ..infrastructure.postgres.finance_service_factory import (
    PostgresFinanceServiceFactory,
)
from ..infrastructure.postgres.session import PostgresDatabase
from ..infrastructure.supabase_auth import SupabaseAccessTokenVerifier
from .hosted_finance_integrations import build_hosted_pluggy


@dataclass(frozen=True)
class HostedServices:
    auth: SupabaseAccessTokenVerifier
    finance: PostgresFinanceServiceFactory
    targets: PostgresDocumentTargetServiceFactory
    reads: PostgresDocumentReadServiceFactory
    classifications: PostgresDocumentClassificationServiceFactory
    groups: PostgresDocumentGroupServiceFactory
    intakes: PostgresDocumentIntakeServiceFactory
    moves: PostgresDriveMovePlanServiceFactory
    pluggy: PluggyApiConnector | None = None


def build_hosted_services(settings: Settings) -> HostedServices:
    required = {
        key: os.getenv(key, "").strip()
        for key in (
            "FINANCE_DATABASE_SECRET_OCID",
            "DOCUMENTS_DATABASE_SECRET_OCID",
            "DOCUMENT_STAGING_NAMESPACE",
            "DOCUMENT_STAGING_BUCKET",
        )
    }
    missing = [key for key, value in required.items() if not value]
    if not settings.supabase_auth_url:
        missing.append("SUPABASE_AUTH_URL")
    if not settings.supabase_auth_publishable_key:
        missing.append("SUPABASE_AUTH_PUBLISHABLE_KEY")
    if missing:
        raise RuntimeError(
            "Hosted request-scoped PostgreSQL composition requires: "
            + ", ".join(missing)
        )
    if not settings.supabase_auth_publishable_key.startswith("sb_publishable_"):
        raise RuntimeError("Hosted Auth requires a public sb_publishable_ key")
    try:
        allowed_owner_id = (os.getenv("FINANCIAL_ALLOWED_OWNER_ID")
                            or os.getenv("DOCUMENT_WORKER_OWNER_ID"))
        auth = SupabaseAccessTokenVerifier(
            settings.supabase_auth_url,
            settings.supabase_auth_publishable_key,
            issuer=settings.supabase_auth_issuer,
            allowed_owner_id=allowed_owner_id,
        )
        staging = OciObjectStorageStagingStore(
            required["DOCUMENT_STAGING_NAMESPACE"],
            required["DOCUMENT_STAGING_BUCKET"],
            prefix=os.getenv("DOCUMENT_STAGING_PREFIX", "document-staging").strip()
            or "document-staging",
        )
        secrets = OciVaultSecretReader()
        finance = PostgresDatabase(
            secrets.get(required["FINANCE_DATABASE_SECRET_OCID"]),
            sslrootcert=os.getenv("POSTGRES_SSL_ROOT_CERT") or None,
        )
        documents = PostgresDatabase(
            secrets.get(required["DOCUMENTS_DATABASE_SECRET_OCID"]),
            sslrootcert=os.getenv("POSTGRES_SSL_ROOT_CERT") or None,
        )
        return HostedServices(
            auth=auth,
            finance=PostgresFinanceServiceFactory(finance, load_category_catalog()),
            targets=PostgresDocumentTargetServiceFactory(documents),
            reads=PostgresDocumentReadServiceFactory(documents),
            classifications=PostgresDocumentClassificationServiceFactory(documents),
            groups=PostgresDocumentGroupServiceFactory(documents),
            intakes=PostgresDocumentIntakeServiceFactory(documents, staging),
            moves=PostgresDriveMovePlanServiceFactory(
                documents, PostgresDriveMoveConnectionProvider(documents, secrets)
            ),
            pluggy=build_hosted_pluggy(
                secrets, os.getenv("PLUGGY_CREDENTIALS_SECRET_OCID"), allowed_owner_id
            ),
        )
    except Exception:  # noqa: BLE001 - credentials/provider details must not enter startup logs.
        raise RuntimeError(
            "Falha na composição hosted; confira Auth, staging e referências OCI de runtime"
        ) from None
