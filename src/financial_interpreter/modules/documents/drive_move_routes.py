"""Authenticated HTTP endpoints for exact Drive move previews and approvals."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

try:
    from pydantic import ConfigDict
except ImportError:  # Pydantic 1 remains supported with compatible FastAPI.

    class _StrictModel(BaseModel):
        class Config:
            extra = "forbid"

    _PLAN_HASH_FIELD = Field(min_length=64, max_length=64, regex=r"^[0-9a-f]{64}$")

else:

    class _StrictModel(BaseModel):
        model_config = ConfigDict(extra="forbid")

    _PLAN_HASH_FIELD = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")

from ..authentication import AuthenticatedPrincipal
from .drive_move_service import (
    DriveMovePlanConflict,
    DriveMovePlanningError,
    DriveMovePlanNotFound,
)
from .drive_move_service_factory import DriveMovePlanServiceFactory
from .routes import _require_same_origin


class DriveMovePreviewRequest(_StrictModel):
    expected_revision: int = Field(strict=True, ge=1)


class DriveMoveApprovalRequest(_StrictModel):
    plan_hash: str = _PLAN_HASH_FIELD


def create_drive_move_plan_router(
    factory: DriveMovePlanServiceFactory,
    get_principal: Callable[[Request], AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/api/documents", tags=["drive-move-plans"])

    def service_for(request: Request):
        return factory.drive_move_plan_service(get_principal(request))

    @router.post("/{document_id}/drive-move-plan/preview")
    def create_preview(
        document_id: str,
        request: Request,
        response: Response,
        payload: DriveMovePreviewRequest,
    ):
        _require_same_origin(request)
        try:
            preview = service_for(request).create_preview(
                document_id, expected_revision=payload.expected_revision
            )
        except DriveMovePlanNotFound as error:
            raise HTTPException(
                status_code=404, detail="Documento não encontrado"
            ) from error
        except DriveMovePlanConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except DriveMovePlanningError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível gerar a prévia de arquivamento.",
            ) from error
        response.headers["Cache-Control"] = "private, no-store"
        return preview.to_dict()

    @router.post("/drive-move-plans/{plan_id}/{plan_item_id}/approve", status_code=202)
    def approve_plan(
        plan_id: str,
        plan_item_id: str,
        request: Request,
        response: Response,
        payload: DriveMoveApprovalRequest,
    ):
        _require_same_origin(request)
        try:
            result = service_for(request).approve(
                plan_id, plan_item_id, expected_plan_hash=payload.plan_hash
            )
        except DriveMovePlanNotFound as error:
            raise HTTPException(
                status_code=404, detail="Prévia não encontrada"
            ) from error
        except DriveMovePlanConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível enfileirar a aprovação.",
            ) from error
        response.headers["Cache-Control"] = "private, no-store"
        return result

    return router


__all__ = [
    "DriveMoveApprovalRequest",
    "DriveMovePreviewRequest",
    "create_drive_move_plan_router",
]
