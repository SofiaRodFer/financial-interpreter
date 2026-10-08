"""Authenticated routes for hosted manual document review."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request

from ..authentication import AuthenticatedPrincipal
from .classification_service import DocumentClassificationService
from .classification_service_factory import DocumentClassificationServiceFactory
from .errors import (
    DocumentNotFound,
    DocumentRevisionConflict,
    DocumentSchemaUnavailable,
    InvalidDocumentGroup,
)
from .routes import ClassificationUpdate, _require_same_origin


def create_document_classification_router(
    factory: DocumentClassificationServiceFactory,
    get_principal: Callable[[Request], AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/api/documents", tags=["document-classification"])

    def service_for(request: Request) -> DocumentClassificationService:
        return factory.document_classification_service(get_principal(request))

    @router.patch("/{document_id}/classification")
    def revise_classification(
        document_id: str, payload: ClassificationUpdate, request: Request
    ):
        _require_same_origin(request)
        service = service_for(request)
        try:
            if not service.is_ready():
                raise HTTPException(
                    status_code=503,
                    detail="O schema documental hospedado não está disponível.",
                )
            item = service.revise_classification(
                document_id,
                expected_revision=payload.expected_revision,
                document_type=payload.document_type,
                category=payload.category,
                target_name=payload.target_name,
                target_id=payload.target_id,
                period=payload.period,
                amount=payload.amount,
                rule_suggestion=None,
            )
        except HTTPException:
            raise
        except DocumentNotFound as error:
            raise HTTPException(
                status_code=404, detail="Documento não encontrado"
            ) from error
        except DocumentRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidDocumentGroup as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except DocumentSchemaUnavailable as error:
            raise HTTPException(
                status_code=503,
                detail="O schema documental hospedado não está disponível.",
            ) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível salvar a revisão do documento hospedado.",
            ) from error

        item["content_url"] = None
        return item

    return router


__all__ = ["create_document_classification_router"]
