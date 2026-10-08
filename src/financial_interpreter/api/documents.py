"""Register owner-scoped document routes before the unavailable legacy fallback."""

from fastapi import HTTPException

from ..modules.documents.rule_draft_routes import create_document_rule_drafts_router
from ..modules.documents.target_routes import create_document_targets_router


def mount_scoped_documents(
    app,
    get_authenticated_principal,
    *,
    document_target_service_factory=None,
    document_group_service_factory=None,
    document_read_service_factory=None,
    document_intake_service_factory=None,
    document_classification_service_factory=None,
    drive_move_plan_service_factory=None,
):
    if document_target_service_factory is not None:
        app.include_router(
            create_document_targets_router(
                document_target_service_factory,
                get_authenticated_principal,
            )
        )
        app.include_router(
            create_document_rule_drafts_router(
                document_target_service_factory,
                get_authenticated_principal,
            )
        )
    if document_group_service_factory is not None:
        from ..modules.documents.group_routes import create_document_group_router

        app.include_router(
            create_document_group_router(
                document_group_service_factory,
                get_authenticated_principal,
            )
        )
    if document_read_service_factory is not None:
        from ..modules.documents.read_routes import create_document_read_router

        app.include_router(
            create_document_read_router(
                document_read_service_factory,
                get_authenticated_principal,
                classification_enabled=(
                    document_classification_service_factory is not None
                ),
                grouping_enabled=document_group_service_factory is not None,
                uploads_enabled=document_intake_service_factory is not None,
                drive_move_enabled=drive_move_plan_service_factory is not None,
            )
        )
    if document_intake_service_factory is not None:
        from ..modules.documents.intake_routes import create_document_intake_router

        app.include_router(
            create_document_intake_router(
                document_intake_service_factory,
                get_authenticated_principal,
            )
        )
    if document_classification_service_factory is not None:
        from ..modules.documents.classification_routes import (
            create_document_classification_router,
        )

        app.include_router(
            create_document_classification_router(
                document_classification_service_factory,
                get_authenticated_principal,
            )
        )
    if drive_move_plan_service_factory is not None:
        from ..modules.documents.drive_move_routes import (
            create_drive_move_plan_router,
        )

        app.include_router(
            create_drive_move_plan_router(
                drive_move_plan_service_factory,
                get_authenticated_principal,
            )
        )

    @app.api_route("/api/documents", methods=["GET", "POST"], include_in_schema=False)
    @app.api_route(
        "/api/documents/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    def unavailable_local_document_route(path: str = ""):
        raise HTTPException(
            status_code=503,
            detail="Este recurso documental ainda depende da configuração local do aplicativo",
        )
