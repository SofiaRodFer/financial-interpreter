"""Rotas da conexão e das provas sintéticas do Google Drive."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Query, Request, Response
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

from ...connectors.google_drive import DriveAccessError, DriveAuthorizationError
from .drive_test_service import DriveTestConflict, DriveTestNotReady, DriveTestService
from .routes import _local_runtime_dependencies, _require_same_origin


class DriveTestConnectionRequest(_StrictModel):
    expected_email: str = Field(min_length=3, max_length=256)
    folder_reference: str = Field(min_length=1, max_length=2048)
    expected_revision: int = Field(ge=0)
    confirm_account_scope: bool


class DriveSyntheticTestRequest(_StrictModel):
    expected_revision: int = Field(ge=0)
    confirm_write_scope: bool
    confirm_synthetic_file: bool


def create_drive_test_router(
    service: DriveTestService,
    *,
    local_runtime_guard: Callable[[], None] | None = None,
) -> APIRouter:
    router = APIRouter(
        prefix="/api/documents/drive-test",
        tags=["google-drive-test"],
        dependencies=_local_runtime_dependencies(local_runtime_guard),
    )

    @router.get("/status")
    def drive_test_status():
        return service.status()

    @router.post("/connect", status_code=202)
    def connect(request: DriveTestConnectionRequest, http_request: Request, response: Response):
        _require_same_origin(http_request)
        if not request.confirm_account_scope:
            raise HTTPException(
                status_code=422,
                detail="Confirme que a autorização de leitura vale para a conta Google dedicada.",
            )
        try:
            result = service.start_connection(
                expected_email=request.expected_email,
                folder_reference=request.folder_reference,
                expected_revision=request.expected_revision,
            )
        except DriveTestNotReady as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except DriveTestConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except (DriveAuthorizationError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.get("/connect/{operation_id}")
    def connection_attempt(operation_id: str):
        attempt = service.get_attempt(operation_id)
        if attempt is None:
            raise HTTPException(status_code=404, detail="Tentativa de conexão não encontrada")
        return attempt

    @router.post("/synthetic-file-test", status_code=202)
    def synthetic_file_test(request: DriveSyntheticTestRequest, http_request: Request, response: Response):
        _require_same_origin(http_request)
        try:
            result = service.start_synthetic_file_test(
                expected_revision=request.expected_revision,
                confirm_write_scope=request.confirm_write_scope,
                confirm_synthetic_file=request.confirm_synthetic_file,
            )
        except DriveTestNotReady as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except DriveTestConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except (DriveAuthorizationError, DriveAccessError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.get("/children")
    def list_test_folder_children(
        page_token: str | None = Query(default=None, max_length=2048),
    ):
        try:
            return service.list_children(page_token=page_token)
        except DriveTestNotReady as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except DriveAuthorizationError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        except DriveAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return router


__all__ = [
    "DriveTestConnectionRequest",
    "DriveSyntheticTestRequest",
    "create_drive_test_router",
]
