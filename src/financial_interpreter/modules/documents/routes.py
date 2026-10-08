"""HTTP fino do organizador documental local."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import BinaryIO
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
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


from ...infrastructure.file_store import BlobStoreError
from .repository import (
    DocumentGroupConflict,
    DocumentGroupRevisionConflict,
    DocumentNotFound,
    DocumentRevisionConflict,
    DocumentSchemaUnavailable,
    InvalidDocumentGroup,
)
from .rules_service import RuleNotFound, RuleService, RulesSchemaUnavailable
from .service import DocumentFileUnavailable, DocumentService


class ClassificationUpdate(_StrictModel):
    document_type: str = Field(max_length=40)
    category: str = Field(max_length=40)
    target_name: str = Field(max_length=120)
    target_id: str = Field(default="", max_length=36)
    period: str = Field(default="", max_length=7)
    amount: str = Field(default="", max_length=32)
    expected_revision: int = Field(ge=1)


class BillPaymentGroupLink(_StrictModel):
    related_document_id: str = Field(min_length=36, max_length=36)
    expected_revision: int = Field(ge=1)
    related_expected_revision: int = Field(ge=1)
    confirm: bool


class BillPaymentGroupMember(_StrictModel):
    related_document_id: str = Field(min_length=36, max_length=36)
    expected_revision: int = Field(ge=1)
    related_expected_revision: int = Field(ge=1)
    expected_group_revision: int = Field(ge=1)
    confirm: bool


class BillPaymentGroupUnlink(_StrictModel):
    expected_group_revision: int = Field(ge=1)


def create_documents_router(
    service: DocumentService,
    rules_service: RuleService | None = None,
    *,
    local_runtime_guard: Callable[[], None] | None = None,
) -> APIRouter:
    router = APIRouter(
        prefix="/api/documents",
        tags=["documents"],
        dependencies=_local_runtime_dependencies(local_runtime_guard),
    )

    def require_ready() -> None:
        if not service.is_ready():
            raise HTTPException(
                status_code=503,
                detail="Acervo documental ainda não inicializado. Execute financial-interpreter init-documents.",
            )

    @router.get("/status")
    def document_status():
        ready = service.is_ready()
        return {
            "ready": ready,
            "grouping_ready": service.is_grouping_ready() if ready else False,
            "storage_mode": "local",
            "uploads_enabled": ready,
            "classification_enabled": ready,
            "content_available": ready,
            "rule_execution_enabled": ready,
            "label_profiles_enabled": ready,
            "drive_test_enabled": ready,
            "message": "Acervo local pronto"
            if ready
            else "Acervo local precisa ser inicializado",
        }

    def require_grouping_ready() -> None:
        require_ready()
        if not service.is_grouping_ready():
            raise HTTPException(
                status_code=409,
                detail="Atualize o acervo com financial-interpreter init-documents para habilitar vínculos entre documentos.",
            )

    @router.post("/{document_id}/payment-groups")
    def create_payment_group(
        document_id: str,
        request: BillPaymentGroupLink,
        http_request: Request,
    ):
        _require_same_origin(http_request)
        require_grouping_ready()
        if not request.confirm:
            raise HTTPException(status_code=422, detail="Confirme que os documentos pertencem à mesma cobrança")
        try:
            return service.create_bill_payment_group(
                document_id,
                request.related_document_id,
                expected_primary_revision=request.expected_revision,
                expected_related_revision=request.related_expected_revision,
            )
        except DocumentNotFound as error:
            raise HTTPException(status_code=404, detail="Documento não encontrado") from error
        except (DocumentRevisionConflict, DocumentGroupConflict) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidDocumentGroup as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DocumentSchemaUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @router.post("/{document_id}/payment-groups/{group_id}/members")
    def add_payment_group_member(
        document_id: str,
        group_id: str,
        request: BillPaymentGroupMember,
        http_request: Request,
    ):
        _require_same_origin(http_request)
        require_grouping_ready()
        if not request.confirm:
            raise HTTPException(status_code=422, detail="Confirme que o documento pertence à mesma cobrança")
        try:
            return service.add_bill_payment_member(
                document_id,
                group_id,
                request.related_document_id,
                expected_anchor_revision=request.expected_revision,
                expected_related_revision=request.related_expected_revision,
                expected_group_revision=request.expected_group_revision,
            )
        except DocumentNotFound as error:
            raise HTTPException(status_code=404, detail="Documento não encontrado") from error
        except (DocumentRevisionConflict, DocumentGroupConflict, DocumentGroupRevisionConflict) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidDocumentGroup as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DocumentSchemaUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @router.delete("/{document_id}/payment-groups/{group_id}/members/{related_document_id}")
    def remove_payment_group_member(
        document_id: str,
        group_id: str,
        related_document_id: str,
        request: BillPaymentGroupUnlink,
        http_request: Request,
    ):
        _require_same_origin(http_request)
        require_grouping_ready()
        try:
            return service.remove_bill_payment_member(
                document_id,
                group_id,
                related_document_id,
                expected_group_revision=request.expected_group_revision,
            )
        except (DocumentGroupConflict, DocumentGroupRevisionConflict) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidDocumentGroup as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DocumentSchemaUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @router.get("")
    def list_documents(limit: int = 50, offset: int = 0):
        require_ready()
        if limit < 1 or limit > 100 or offset < 0:
            raise HTTPException(status_code=400, detail="Paginação inválida")
        try:
            return {
                "items": service.list_documents(limit=limit, offset=offset),
                **service.summary(),
                "limit": limit,
                "offset": offset,
            }
        except DocumentSchemaUnavailable:
            require_ready()
            raise

    @router.post("/upload")
    async def upload_documents(request: Request, files: list[UploadFile] = File(...)):
        _require_same_origin(request)
        require_ready()
        if not files:
            raise HTTPException(status_code=400, detail="Selecione ao menos um arquivo")
        if len(files) > 10:
            raise HTTPException(
                status_code=413, detail="Envie no máximo 10 arquivos por lote"
            )
        results: list[dict[str, object]] = []
        for upload in files:
            try:
                results.append(
                    {
                        "status": "stored",
                        **service.receive(upload.file, upload.filename),
                    }
                )
            except BlobStoreError as error:
                results.append(
                    {
                        "status": "failed",
                        "name": upload.filename or "arquivo",
                        "error": _safe_upload_error(error),
                    }
                )
            except DocumentSchemaUnavailable:
                require_ready()
            finally:
                await upload.close()
        return {"items": results}

    @router.get("/{document_id}/content")
    def document_content(document_id: str):
        require_ready()
        try:
            source, mime_type, filename, size_bytes = service.content(document_id)
        except DocumentNotFound as error:
            raise HTTPException(
                status_code=404, detail="Documento não encontrado"
            ) from error
        except DocumentFileUnavailable as error:
            raise HTTPException(
                status_code=410, detail="Arquivo indisponível ou corrompido"
            ) from error
        disposition = (
            "inline"
            if mime_type in {"application/pdf", "image/png", "image/jpeg"}
            else "attachment"
        )
        content_disposition = (
            f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}"
        )
        return StreamingResponse(
            _stream_blob(source),
            media_type=mime_type,
            headers={
                "Content-Disposition": content_disposition,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
                "Content-Length": str(size_bytes),
            },
        )

    @router.get("/{document_id}/text")
    def document_text(document_id: str):
        require_ready()
        try:
            return service.extract_source_text(document_id)
        except DocumentNotFound as error:
            raise HTTPException(status_code=404, detail="Documento não encontrado") from error
        except DocumentFileUnavailable as error:
            raise HTTPException(status_code=410, detail="Arquivo indisponível ou corrompido") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.get("/{document_id}")
    def get_document(document_id: str):
        require_ready()
        item = service.get_document(document_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Documento não encontrado")
        item["content_url"] = f"/api/documents/{document_id}/content"
        if rules_service is not None and rules_service.is_ready():
            try:
                item["rule_suggestion"] = rules_service.suggest_document(document_id)
            except (RulesSchemaUnavailable, RuleNotFound):
                item["rule_suggestion"] = None
        return item

    @router.patch("/{document_id}/classification")
    def revise_classification(
        document_id: str, request: ClassificationUpdate, http_request: Request
    ):
        _require_same_origin(http_request)
        require_ready()
        try:
            suggestion = None
            if rules_service is not None and rules_service.is_ready():
                try:
                    suggestion = rules_service.suggest_document(document_id)
                except (RuleNotFound, RulesSchemaUnavailable):
                    suggestion = None
            return service.revise_classification(
                document_id,
                expected_revision=request.expected_revision,
                document_type=request.document_type,
                category=request.category,
                target_name=request.target_name,
                target_id=request.target_id,
                period=request.period,
                amount=request.amount,
                rule_suggestion=suggestion,
            )
        except DocumentNotFound as error:
            raise HTTPException(
                status_code=404, detail="Documento não encontrado"
            ) from error
        except DocumentRevisionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return router


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return
    parsed = urlsplit(origin)
    if origin == "null" or parsed.netloc != request.headers.get("host"):
        raise HTTPException(
            status_code=403, detail="Origem da solicitação não autorizada"
        )


def _local_runtime_dependencies(
    local_runtime_guard: Callable[[], None] | None,
) -> list[object]:
    return [Depends(local_runtime_guard)] if local_runtime_guard is not None else []


def _safe_upload_error(error: BlobStoreError) -> str:
    message = str(error)
    if "ultrapassa" in message:
        return "file_too_large"
    if "Formato não suportado" in message or "não é um formato" in message:
        return "unsupported_format"
    return "file_rejected"


def _stream_blob(source: BinaryIO) -> Iterator[bytes]:
    try:
        while chunk := source.read(64 * 1024):
            yield chunk
    finally:
        source.close()


__all__ = ["ClassificationUpdate", "create_documents_router"]
