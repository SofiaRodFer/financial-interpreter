"""Authenticated request-scoped API for document rule drafts."""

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
from .rule_drafts import DocumentRuleDraftService
from .service_factory import DocumentTargetServiceFactory
from .target_errors import RuleNotFound, RuleRevisionConflict, RulesSchemaUnavailable


class RuleDraftUpdate(_StrictModel):
    expected_revision: int = Field(ge=1)
    rule: dict[str, object]


def create_document_rule_drafts_router(
    factory: DocumentTargetServiceFactory,
    get_principal: Callable[[Request], AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/api/documents", tags=["document-rule-drafts"])

    def service_for(request: Request) -> DocumentRuleDraftService:
        return factory.document_rule_draft_service(get_principal(request))

    def require_ready(request: Request) -> DocumentRuleDraftService:
        service = service_for(request)
        try:
            ready = service.is_ready()
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="O serviço de rascunhos documentais está indisponível.",
            ) from error
        if not ready:
            raise HTTPException(
                status_code=503,
                detail="O armazenamento de regras documentais não está disponível.",
            )
        return service

    @router.get("/rules")
    def list_rules(request: Request):
        return {"items": require_ready(request).list_rules()}

    @router.post("/rules", status_code=201)
    def create_rule(request: Request, rule: dict[str, object]):
        _require_same_origin(request)
        try:
            return require_ready(request).save_draft(rule)
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.put("/rules/{rule_id}")
    def update_rule(rule_id: str, request: Request, payload: RuleDraftUpdate):
        _require_same_origin(request)
        try:
            return require_ready(request).save_draft(
                payload.rule,
                rule_id,
                expected_revision=payload.expected_revision,
            )
        except RuleNotFound as error:
            raise HTTPException(
                status_code=404, detail="Regra não encontrada"
            ) from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return router


__all__ = ["RuleDraftUpdate", "create_document_rule_drafts_router"]
