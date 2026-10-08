"""Authenticated API routes for request-scoped document targets."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

try:
    from pydantic import ConfigDict
except ImportError:  # Pydantic 1 remains supported with compatible FastAPI.

    class _StrictModel(BaseModel):
        class Config:
            extra = "forbid"

else:

    class _StrictModel(BaseModel):
        model_config = ConfigDict(extra="forbid")


from ..authentication import AuthenticatedPrincipal
from .routes import _require_same_origin
from .service_factory import DocumentTargetServiceFactory
from .target_errors import RuleNotFound, RuleRevisionConflict
from .targets import DocumentTargetService


class TargetCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(max_length=40)
    folder_label: str = Field(min_length=1, max_length=120)
    allow_shared_destination: bool = False


class TargetUpdate(TargetCreate):
    active: bool
    expected_revision: int = Field(ge=1)


def create_document_targets_router(
    factory: DocumentTargetServiceFactory,
    get_principal: Callable[[Request], AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(
        prefix="/api/documents",
        tags=["document-targets"],
    )

    def service_for(request: Request) -> DocumentTargetService:
        return factory.document_target_service(get_principal(request))

    def require_ready(request: Request) -> DocumentTargetService:
        service = service_for(request)
        try:
            ready = service.is_ready()
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="O serviço de destinos documentais está indisponível.",
            ) from error
        if not ready:
            raise HTTPException(
                status_code=503,
                detail="O cadastro de destinos documentais ainda não está disponível.",
            )
        return service

    @router.get("/configuration/status")
    def configuration_status(request: Request):
        service = service_for(request)
        try:
            ready = service.is_ready()
        except Exception:
            ready = False
        return {
            "ready": ready,
            "message": "Destinos documentais hospedados prontos"
            if ready
            else "O cadastro de destinos documentais ainda não está disponível",
        }

    @router.get("/accounts")
    def list_accounts(request: Request):
        return {"items": require_ready(request).list_targets("account")}

    @router.post("/accounts", status_code=201)
    def create_account(request: Request, payload: TargetCreate):
        _require_same_origin(request)
        try:
            return require_ready(request).create_target(
                "account",
                payload.name,
                payload.folder_label,
                payload.category,
                payload.allow_shared_destination,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.patch("/accounts/{target_id}")
    def update_account(target_id: str, request: Request, payload: TargetUpdate):
        _require_same_origin(request)
        try:
            return require_ready(request).update_target(
                target_id,
                kind="account",
                expected_revision=payload.expected_revision,
                name=payload.name,
                folder_label=payload.folder_label,
                category=payload.category,
                active=payload.active,
                allow_shared_destination=payload.allow_shared_destination,
            )
        except RuleNotFound as error:
            raise HTTPException(
                status_code=404, detail="Conta recorrente não encontrada"
            ) from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.get("/subjects")
    def list_subjects(request: Request):
        return {"items": require_ready(request).list_targets("subject")}

    @router.post("/subjects", status_code=201)
    def create_subject(request: Request, payload: TargetCreate):
        _require_same_origin(request)
        try:
            return require_ready(request).create_target(
                "subject",
                payload.name,
                payload.folder_label,
                payload.category,
                payload.allow_shared_destination,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.patch("/subjects/{target_id}")
    def update_subject(target_id: str, request: Request, payload: TargetUpdate):
        _require_same_origin(request)
        try:
            return require_ready(request).update_target(
                target_id,
                kind="subject",
                expected_revision=payload.expected_revision,
                name=payload.name,
                folder_label=payload.folder_label,
                category=payload.category,
                active=payload.active,
                allow_shared_destination=payload.allow_shared_destination,
            )
        except RuleNotFound as error:
            raise HTTPException(
                status_code=404, detail="Assunto não encontrado"
            ) from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return router


__all__ = ["TargetCreate", "TargetUpdate", "create_document_targets_router"]
