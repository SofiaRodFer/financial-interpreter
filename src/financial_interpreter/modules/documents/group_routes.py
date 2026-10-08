"""Authenticated API for confirmed bill and payment-receipt relationships."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request

from ..authentication import AuthenticatedPrincipal
from .errors import (
    DocumentGroupConflict,
    DocumentGroupRevisionConflict,
    DocumentNotFound,
    DocumentRevisionConflict,
    DocumentSchemaUnavailable,
    InvalidDocumentGroup,
)
from .group_service_factory import DocumentGroupServiceFactory
from .groups import DocumentGroupService
from .routes import (
    BillPaymentGroupLink,
    BillPaymentGroupMember,
    BillPaymentGroupUnlink,
    _require_same_origin,
)


def create_document_group_router(
    factory: DocumentGroupServiceFactory,
    get_principal: Callable[[Request], AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/api/documents", tags=["document-groups"])

    def service_for(request: Request) -> DocumentGroupService:
        return factory.document_group_service(get_principal(request))

    def require_grouping_ready(service: DocumentGroupService) -> None:
        try:
            ready = service.is_grouping_ready()
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="O agrupamento de documentos hospedado está indisponível.",
            ) from error
        if not ready:
            raise HTTPException(
                status_code=409,
                detail="O schema de agrupamento de documentos ainda não está disponível.",
            )

    @router.post("/{document_id}/payment-groups")
    def create_payment_group(
        document_id: str, payload: BillPaymentGroupLink, request: Request
    ):
        _require_same_origin(request)
        if not payload.confirm:
            raise HTTPException(
                status_code=422,
                detail="Confirme que os documentos pertencem à mesma cobrança",
            )
        service = service_for(request)
        require_grouping_ready(service)
        try:
            return service.create_bill_payment_group(
                document_id,
                payload.related_document_id,
                expected_primary_revision=payload.expected_revision,
                expected_related_revision=payload.related_expected_revision,
            )
        except DocumentNotFound as error:
            raise HTTPException(
                status_code=404, detail="Documento não encontrado"
            ) from error
        except (
            DocumentRevisionConflict,
            DocumentGroupConflict,
            DocumentGroupRevisionConflict,
        ) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidDocumentGroup as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DocumentSchemaUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível vincular os documentos hospedados.",
            ) from error

    @router.post("/{document_id}/payment-groups/{group_id}/members")
    def add_payment_group_member(
        document_id: str,
        group_id: str,
        payload: BillPaymentGroupMember,
        request: Request,
    ):
        _require_same_origin(request)
        if not payload.confirm:
            raise HTTPException(
                status_code=422,
                detail="Confirme que o documento pertence à mesma cobrança",
            )
        service = service_for(request)
        require_grouping_ready(service)
        try:
            return service.add_bill_payment_member(
                document_id,
                group_id,
                payload.related_document_id,
                expected_anchor_revision=payload.expected_revision,
                expected_related_revision=payload.related_expected_revision,
                expected_group_revision=payload.expected_group_revision,
            )
        except DocumentNotFound as error:
            raise HTTPException(
                status_code=404, detail="Documento não encontrado"
            ) from error
        except (
            DocumentRevisionConflict,
            DocumentGroupConflict,
            DocumentGroupRevisionConflict,
        ) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidDocumentGroup as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DocumentSchemaUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível atualizar a cobrança hospedada.",
            ) from error

    @router.delete(
        "/{document_id}/payment-groups/{group_id}/members/{related_document_id}"
    )
    def remove_payment_group_member(
        document_id: str,
        group_id: str,
        related_document_id: str,
        payload: BillPaymentGroupUnlink,
        request: Request,
    ):
        _require_same_origin(request)
        service = service_for(request)
        require_grouping_ready(service)
        try:
            return service.remove_bill_payment_member(
                document_id,
                group_id,
                related_document_id,
                expected_group_revision=payload.expected_group_revision,
            )
        except (
            DocumentGroupConflict,
            DocumentGroupRevisionConflict,
        ) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidDocumentGroup as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DocumentSchemaUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível atualizar a cobrança hospedada.",
            ) from error

    return router


__all__ = ["create_document_group_router"]
