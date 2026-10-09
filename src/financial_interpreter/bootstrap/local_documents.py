"""Mount the legacy document library only in the local runtime."""

from dataclasses import is_dataclass, replace
from types import SimpleNamespace

from ..infrastructure import build_document_infrastructure
from ..modules.documents.drive_routes import create_drive_test_router
from ..modules.documents.drive_test_service import DriveTestService
from ..modules.documents.repository import DocumentRepository
from ..modules.documents.routes import create_documents_router
from ..modules.documents.rules_routes import create_rules_router
from ..modules.documents.rules_service import RuleService
from ..modules.documents.service import DocumentService


def mount_local_documents(
    app,
    *,
    settings,
    base_settings,
    store,
    keychain,
    document_service=None,
    drive_test_service=None,
    local_runtime_guard=None,
    initialize_schema=False,
):
    configured_documents_database = (
        getattr(settings, "documents_database_path", None) or store.path
    )
    if is_dataclass(settings):
        document_settings = replace(
            settings,
            database_path=store.path,
            documents_database_path=configured_documents_database,
        )
    else:
        # Compatibilidade com Settings simples injetados por integrações antigas.
        document_settings = SimpleNamespace(
            database_path=store.path,
            documents_database_path=configured_documents_database,
            documents_root=getattr(settings, "documents_root", None),
        )
    document_infrastructure = build_document_infrastructure(document_settings)
    if initialize_schema:
        # Desktop startup uses the same transactional, backed-up migrations as CLI.
        document_infrastructure.initialize_schema()
    if document_service is None:
        document_service = DocumentService(
            DocumentRepository(document_infrastructure.database),
            document_infrastructure.blobs,
        )

    documents_database = document_infrastructure.database
    document_rules = RuleService(documents_database, document_service)
    if drive_test_service is None:
        drive_test_service = DriveTestService(
            documents_database,
            keychain,
            lambda: getattr(
                settings,
                "google_drive_test_client_file",
                base_settings.google_drive_test_client_file,
            ),
            expected_email=lambda: getattr(settings, "google_account_email", None),
        )

    app.include_router(
        create_rules_router(
            document_rules,
            local_runtime_guard=local_runtime_guard,
        )
    )
    app.include_router(
        create_documents_router(
            document_service,
            document_rules,
            local_runtime_guard=local_runtime_guard,
        )
    )
    app.include_router(
        create_drive_test_router(
            drive_test_service,
            local_runtime_guard=local_runtime_guard,
        )
    )
