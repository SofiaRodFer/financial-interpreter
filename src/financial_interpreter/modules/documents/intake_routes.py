"""Authenticated HTTP entry point for local uploads and future message bridges."""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Callable

from fastapi import APIRouter, Header, HTTPException, Query, Request

from ...infrastructure.file_store import BlobTooLarge, UnsupportedBlob
from ..authentication import AuthenticatedPrincipal
from .intake_service import (
    DocumentIntakeConflict,
    DocumentIntakeError,
    DocumentIntakeNotFound,
    DocumentIntakeService,
    DocumentIntakeTooLarge,
)
from .intake_service_factory import DocumentIntakeServiceFactory
from .routes import _require_same_origin


def create_document_intake_router(
    factory: DocumentIntakeServiceFactory,
    get_principal: Callable[[Request], AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/api/document-intakes", tags=["document-intakes"])

    def service_for(request: Request) -> DocumentIntakeService:
        return factory.document_intake_service(get_principal(request))

    @router.post("", status_code=202)
    async def receive_document(
        request: Request,
        filename: str = Query(min_length=1, max_length=255),
        idempotency_key: str = Header(
            alias="Idempotency-Key", min_length=1, max_length=240
        ),
    ):
        _require_same_origin(request)
        if request.headers.get("content-encoding", "identity").lower() != "identity":
            raise HTTPException(
                status_code=415, detail="Codificação do arquivo não aceita"
            )

        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                raise HTTPException(
                    status_code=400, detail="Content-Length inválido"
                ) from None
            if declared_length < 0:
                raise HTTPException(status_code=400, detail="Content-Length inválido")

        try:
            service = service_for(request)
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="A entrada documental está indisponível.",
            ) from error

        if content_length is not None and declared_length > service.max_bytes:
            raise HTTPException(
                status_code=413, detail="O arquivo excede o limite permitido"
            )

        try:
            with tempfile.SpooledTemporaryFile(
                max_size=1_000_000, mode="w+b"
            ) as source:
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > service.max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail="O arquivo excede o limite permitido",
                        )
                    await asyncio.to_thread(source.write, chunk)
                if size == 0:
                    raise HTTPException(status_code=400, detail="O arquivo está vazio")
                source.seek(0)
                return await asyncio.to_thread(
                    service.receive,
                    source,
                    filename,
                    source_kind="local_upload",
                    idempotency_key=idempotency_key,
                )
        except HTTPException:
            raise
        except UnsupportedBlob as error:
            raise HTTPException(
                status_code=415,
                detail="Formato não suportado; envie PDF, PNG, JPEG ou XML.",
            ) from error
        except BlobTooLarge as error:
            raise HTTPException(
                status_code=413, detail="O arquivo excede o limite permitido"
            ) from error
        except DocumentIntakeTooLarge as error:
            raise HTTPException(
                status_code=413, detail="O arquivo excede o limite permitido"
            ) from error
        except DocumentIntakeNotFound as error:
            raise HTTPException(
                status_code=404, detail="Entrada não encontrada"
            ) from error
        except DocumentIntakeConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except DocumentIntakeError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(
                status_code=422, detail="O arquivo foi rejeitado"
            ) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível registrar a entrada documental. Tente novamente com a mesma chave de idempotência.",
            ) from error

    @router.get("/{intake_id}")
    def get_intake(intake_id: str, request: Request):
        _require_same_origin(request)
        try:
            return service_for(request).get(intake_id)
        except DocumentIntakeNotFound as error:
            raise HTTPException(
                status_code=404, detail="Entrada não encontrada"
            ) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail="Não foi possível consultar o estado da entrada documental.",
            ) from error

    return router


__all__ = ["create_document_intake_router"]
