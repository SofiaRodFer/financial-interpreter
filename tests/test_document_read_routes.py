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

    def is_grouping_ready(self):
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


@pytest.mark.parametrize(
    "classification_enabled,grouping_enabled",
    [(False, False), (True, False), (False, True), (True, True)],
)
def test_document_status_only_enables_mounted_write_capabilities(
    classification_enabled, grouping_enabled
):
    app = FastAPI()
    app.include_router(
        create_document_read_router(
            _Factory(),
            lambda _: AuthenticatedPrincipal(owner_id=UUID(int=1)),
            classification_enabled=classification_enabled,
            grouping_enabled=grouping_enabled,
        )
    )

    with TestClient(app) as client:
        response = client.get("/api/documents/status")

    assert response.status_code == 200
    assert response.json()["classification_enabled"] is classification_enabled
    assert response.json()["grouping_ready"] is grouping_enabled


def test_document_status_reports_mounted_drive_move_capability():
    app = FastAPI()
    app.include_router(
        create_document_read_router(
            _Factory(),
            lambda _: AuthenticatedPrincipal(owner_id=UUID(int=1)),
            drive_move_enabled=True,
        )
    )

    with TestClient(app) as client:
        response = client.get("/api/documents/status")

    assert response.status_code == 200
    assert response.json()["drive_move_enabled"] is True
