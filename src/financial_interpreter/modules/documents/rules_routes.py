"""HTTP local do cadastro de destinos e das regras documentais."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

try:
    from pydantic import ConfigDict
except ImportError:  # Pydantic 1 ainda pode ser instalado com FastAPI compatível.

    class _StrictModel(BaseModel):
        class Config:
            extra = "forbid"
else:

    class _StrictModel(BaseModel):
        model_config = ConfigDict(extra="forbid")


from .routes import _local_runtime_dependencies, _require_same_origin
from .rules_service import (
    RuleNotFound,
    RuleRevisionConflict,
    RuleService,
    RulesSchemaUnavailable,
    RuleTestConflict,
)
from .service import DocumentFileUnavailable, DocumentNotFound


class TargetCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(max_length=40)
    folder_label: str = Field(min_length=1, max_length=120)
    allow_shared_destination: bool = False


class TargetUpdate(TargetCreate):
    active: bool
    expected_revision: int = Field(ge=1)


class RuleDraftUpdate(_StrictModel):
    expected_revision: int = Field(ge=1)
    rule: dict[str, object]


class RuleTestRequest(_StrictModel):
    expected_revision: int = Field(ge=1)
    draft_hash: str = Field(min_length=64, max_length=64)
    positive_document_ids: list[str] = Field(min_length=1, max_length=20)
    negative_document_ids: list[str] = Field(min_length=1, max_length=20)


class RulePublishRequest(_StrictModel):
    expected_revision: int = Field(ge=1)
    test_run_id: str = Field(min_length=36, max_length=36)


class RuleActivationRequest(_StrictModel):
    expected_revision: int = Field(ge=1)
    enabled: bool


class LabelProfileDraftRequest(_StrictModel):
    expected_revision: int = Field(ge=0)
    profile: dict[str, object]


class LabelProfileTestRequest(_StrictModel):
    expected_revision: int = Field(ge=1)
    draft_hash: str = Field(min_length=64, max_length=64)
    document_id: str = Field(min_length=36, max_length=36)


class LabelProfilePublishRequest(_StrictModel):
    expected_revision: int = Field(ge=1)
    test_run_id: str = Field(min_length=36, max_length=36)


class LabelProfileActivationRequest(_StrictModel):
    expected_revision: int = Field(ge=0)
    enabled: bool


def create_rules_router(
    service: RuleService,
    *,
    local_runtime_guard: Callable[[], None] | None = None,
) -> APIRouter:
    router = APIRouter(
        prefix="/api/documents",
        tags=["document-rules"],
        dependencies=_local_runtime_dependencies(local_runtime_guard),
    )

    def require_ready() -> None:
        if not service.is_ready():
            raise HTTPException(
                status_code=503,
                detail="O cadastro e as regras ainda não foram inicializados. Feche o app e execute financial-interpreter init-documents.",
            )

    @router.get("/configuration/status")
    def configuration_status():
        ready = service.is_ready()
        return {
            "ready": ready,
            "message": "Contas e regras locais prontos" if ready else "A migração de contas e regras ainda não foi aplicada",
        }

    @router.get("/targets/{target_id}/label-profile")
    def get_label_profile(target_id: str):
        require_ready()
        try:
            return service.get_label_profile(target_id)
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Conta ou assunto não encontrado") from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @router.put("/targets/{target_id}/label-profile")
    def save_label_profile(target_id: str, request: Request, payload: LabelProfileDraftRequest):
        _require_same_origin(request)
        require_ready()
        try:
            return service.save_label_profile(
                target_id, expected_revision=payload.expected_revision, profile=payload.profile
            )
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Conta ou assunto não encontrado") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/targets/{target_id}/label-profile/test")
    def test_label_profile(target_id: str, request: Request, payload: LabelProfileTestRequest):
        _require_same_origin(request)
        require_ready()
        try:
            return service.test_label_profile(
                target_id, expected_revision=payload.expected_revision,
                draft_hash=payload.draft_hash, document_id=payload.document_id,
            )
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Perfil ou documento não encontrado") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except DocumentNotFound as error:
            raise HTTPException(status_code=404, detail="Documento de teste não encontrado") from error
        except DocumentFileUnavailable as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/targets/{target_id}/label-profile/activation")
    def activate_label_profile(
        target_id: str, request: Request, payload: LabelProfileActivationRequest
    ):
        _require_same_origin(request)
        require_ready()
        try:
            return service.set_label_profile_enabled(
                target_id, expected_revision=payload.expected_revision, enabled=payload.enabled
            )
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Perfil ou cadastro não encontrado") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/targets/{target_id}/label-profile/publish")
    def publish_label_profile(target_id: str, request: Request, payload: LabelProfilePublishRequest):
        _require_same_origin(request)
        require_ready()
        try:
            return service.publish_label_profile(
                target_id, expected_revision=payload.expected_revision,
                test_run_id=payload.test_run_id,
            )
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Perfil não encontrado") from error
        except (RuleRevisionConflict, RuleTestConflict) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except DocumentNotFound as error:
            raise HTTPException(status_code=404, detail="Documento de teste não encontrado") from error
        except DocumentFileUnavailable as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.get("/documents/{document_id}/label-profile-fields")
    def label_profile_fields(document_id: str, target_id: str):
        require_ready()
        try:
            return service.label_fields_for_document(document_id, target_id)
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Documento ou cadastro não encontrado") from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except DocumentFileUnavailable as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.get("/accounts")
    def list_accounts():
        require_ready()
        return {"items": service.list_targets("account")}

    @router.post("/accounts", status_code=201)
    def create_account(request: Request, payload: TargetCreate):
        _require_same_origin(request)
        require_ready()
        try:
            return service.create_target(
                "account", payload.name, payload.folder_label, payload.category,
                payload.allow_shared_destination,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.patch("/accounts/{target_id}")
    def update_account(target_id: str, request: Request, payload: TargetUpdate):
        _require_same_origin(request)
        require_ready()
        try:
            return service.update_target(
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
            raise HTTPException(status_code=404, detail="Conta recorrente não encontrada") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.get("/subjects")
    def list_subjects():
        require_ready()
        return {"items": service.list_targets("subject")}

    @router.post("/subjects", status_code=201)
    def create_subject(request: Request, payload: TargetCreate):
        _require_same_origin(request)
        require_ready()
        try:
            return service.create_target(
                "subject", payload.name, payload.folder_label, payload.category,
                payload.allow_shared_destination,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.patch("/subjects/{target_id}")
    def update_subject(target_id: str, request: Request, payload: TargetUpdate):
        _require_same_origin(request)
        require_ready()
        try:
            return service.update_target(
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
            raise HTTPException(status_code=404, detail="Assunto não encontrado") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.get("/rules")
    def list_rules():
        require_ready()
        return {"items": service.list_rules()}

    @router.post("/rules", status_code=201)
    def create_rule(request: Request, rule: dict[str, object]):
        _require_same_origin(request)
        require_ready()
        try:
            saved = service.save_draft(rule)
            return saved
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.put("/rules/{rule_id}")
    def update_rule(rule_id: str, request: Request, payload: RuleDraftUpdate):
        _require_same_origin(request)
        require_ready()
        try:
            return service.save_draft(payload.rule, rule_id, payload.expected_revision)
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Regra não encontrada") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/rules/{rule_id}/test")
    def test_rule(rule_id: str, request: Request, payload: RuleTestRequest):
        _require_same_origin(request)
        require_ready()
        try:
            return service.test_rule(
                rule_id,
                expected_revision=payload.expected_revision,
                draft_hash=payload.draft_hash,
                positive_ids=payload.positive_document_ids,
                negative_ids=payload.negative_document_ids,
            )
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Regra ou documento não encontrado") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/rules/{rule_id}/publish")
    def publish_rule(rule_id: str, request: Request, payload: RulePublishRequest):
        _require_same_origin(request)
        require_ready()
        try:
            return service.publish_rule(
                rule_id,
                expected_revision=payload.expected_revision,
                test_run_id=payload.test_run_id,
            )
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Regra não encontrada") from error
        except (RuleRevisionConflict, RuleTestConflict) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/rules/{rule_id}/activation")
    def set_rule_activation(
        rule_id: str, request: Request, payload: RuleActivationRequest
    ):
        _require_same_origin(request)
        require_ready()
        try:
            return service.set_rule_enabled(
                rule_id,
                expected_revision=payload.expected_revision,
                enabled=payload.enabled,
            )
        except RuleNotFound as error:
            raise HTTPException(status_code=404, detail="Regra não encontrada") from error
        except RuleRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RulesSchemaUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return router


__all__ = ["create_rules_router"]
