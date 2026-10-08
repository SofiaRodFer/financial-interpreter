"""Authenticated API for hosted document status and metadata reads."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Query, Request

from ..authentication import AuthenticatedPrincipal
from .errors import DocumentNotFound
from .read_service import DocumentReadService
from .read_service_factory import DocumentReadServiceFactory


def create_document_read_router(
    factory: DocumentReadServiceFactory,
    get_principal: Callable[[Request], AuthenticatedPrincipal],
    *,
    classification_enabled: bool = False,
    grouping_enabled: bool = False,
    uploads_enabled: bool = False,
    drive_move_enabled: bool = False,
) -> APIRouter:
    router = APIRouter(prefix="/api/documents", tags=["document-reads"])

    def service_for(request: Request) -> DocumentReadService:
        return factory.document_read_service(get_principal(request))

    def require_ready(request: Request) -> DocumentReadService:
        service = service_for(request)
        try:
            ready = service.is_ready()
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="O acervo documental hospedado está indisponível.",
            ) from error
        if not ready:
            raise HTTPException(
                status_code=503,
                detail="O schema documental hospedado não está disponível.",
            )
        return service

    @router.get("/status")
    def document_status(request: Request):
        service = service_for(request)
        try:
            ready = service.is_ready()
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="O acervo documental hospedado está indisponível.",
            ) from error
        try:
            grouping_ready = ready and grouping_enabled and service.is_grouping_ready()
        except Exception:
            grouping_ready = False
        return {
            "ready": ready,
            "grouping_ready": grouping_ready,
            "storage_mode": "hosted",
            "uploads_enabled": uploads_enabled,
            "classification_enabled": classification_enabled,
            "content_available": False,
            "rule_execution_enabled": False,
            "label_profiles_enabled": False,
            "drive_test_enabled": False,
            "drive_move_enabled": drive_move_enabled,
            "message": "Acervo hospedado disponível para consulta e revisão de classificação"
            if ready
            else "O schema documental hospedado não está disponível",
        }

    @router.get("")
    def list_documents(
        request: Request,
        limit: int = Query(default=100, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ):
        try:
            return require_ready(request).list_documents(limit=limit, offset=offset)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível consultar o acervo documental hospedado.",
            ) from error

    @router.get("/{document_id}")
    def get_document(document_id: str, request: Request):
        try:
            return require_ready(request).get_document(document_id)
        except DocumentNotFound as error:
            raise HTTPException(
                status_code=404, detail="Documento não encontrado"
            ) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível abrir os metadados deste documento.",
            ) from error

    return router


__all__ = ["create_document_read_router"]
