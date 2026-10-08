from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from financial_interpreter.modules.authentication import AuthenticatedPrincipal
from financial_interpreter.modules.documents.read_routes import (
    create_document_read_router,
)
from financial_interpreter.modules.documents.read_service import DocumentReadService


class _ReadyRepository:
    def is_ready(self):
        return True

    def list(self, *, limit=50, offset=0):
        return []

    def summary(self):
        return {"total": 0, "pending": 0}

    def get(self, document_id):
        return None


class _Factory:
    def document_read_service(self, principal):
        return DocumentReadService(_ReadyRepository())


@pytest.mark.parametrize("classification_enabled", [False, True])
def test_document_status_only_enables_mounted_classification_api(
    classification_enabled,
):
    app = FastAPI()
    app.include_router(
        create_document_read_router(
            _Factory(),
            lambda _: AuthenticatedPrincipal(owner_id=UUID(int=1)),
            classification_enabled=classification_enabled,
        )
    )

    with TestClient(app) as client:
        response = client.get("/api/documents/status")

    assert response.status_code == 200
    assert response.json()["classification_enabled"] is classification_enabled
