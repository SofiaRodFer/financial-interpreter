from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from financial_interpreter.connectors.google_drive_blob_store import (
    _BLOB_HASH_PROPERTY,
)
from financial_interpreter.modules.authentication import AuthenticatedPrincipal
from financial_interpreter.modules.documents.drive_move_routes import (
    create_drive_move_plan_router,
)
from financial_interpreter.modules.documents.drive_move_service import (
    DriveMovePlanConflict,
    DriveMovePlanningError,
    DriveMovePlanService,
    ResolvedDriveMoveTarget,
)

_OWNER = UUID("8f32b534-5b45-465f-83fd-8a3f40d44f89")
_NOW = datetime(2026, 10, 8, 12, tzinfo=UTC)
_HASH = "a" * 64
_ROOT = "test-root-001"
_FILE_ID = "test-file-001"


class _Request:
    def __init__(self, response):
        self.response = response

    def execute(self):
        return dict(self.response)


class _DriveFiles:
    def __init__(self, *, movable=True):
        self.root = {
            "id": _ROOT,
            "name": "Documentos de teste",
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [],
            "trashed": False,
            "capabilities": {"canAddChildren": True},
        }
        self.file = {
            "id": _FILE_ID,
            "name": "conta-outubro.pdf",
            "mimeType": "application/pdf",
            "parents": [_ROOT],
            "size": "17",
            "trashed": False,
            "appProperties": {_BLOB_HASH_PROPERTY: _HASH},
            "capabilities": {"canMoveItemWithinDrive": movable},
        }

    def get(self, **kwargs):
        return _Request(self.root if kwargs["fileId"] == _ROOT else self.file)


class _Drive:
    def __init__(self, *, movable=True):
        self._files = _DriveFiles(movable=movable)

    def files(self):
        return self._files


class _UnavailableFiles:
    def get(self, **_kwargs):
        raise RuntimeError("synthetic Drive outage")


class _UnavailableDrive:
    def files(self):
        return _UnavailableFiles()


class _Documents:
    def __init__(self, classification=None, revision=3):
        self.document = {
            "id": "doc-001",
            "name": "conta-outubro.pdf",
            "revision": revision,
            "sha256": _HASH,
            "size_bytes": 17,
            "mime_type": "application/pdf",
            "storage_key": f"gdrive:{_FILE_ID}",
            "classification": classification
            or {
                "confirmed": True,
                "category": "Contas",
                "target_id": "account-001",
                "target_name": "Energia",
                "period": "2026-10",
            },
        }

    def get(self, document_id):
        return self.document if document_id == self.document["id"] else None


class _Targets:
    def __init__(self, *, period_layout="YYYY/MM"):
        self.items = [
            {
                "id": "account-001",
                "kind": "account",
                "name": "Energia elétrica",
                "category": "Contas",
                "active": True,
                "folder_label": "Energia",
                "period_layout": period_layout,
            }
        ]

    def list_targets(self, _kind):
        return self.items


class _Connections:
    def __init__(self, *, drive=None):
        self.drive = drive or _Drive()

    def resolve(self, _owner_id, _target_id):
        return ResolvedDriveMoveTarget(
            target_id="account-001",
            category="Contas",
            folder_label="Energia",
            period_layout="YYYY/MM",
            connection_id="drive-test",
            root_folder_id=_ROOT,
            drive_resource=self.drive,
        )


class _Plans:
    def __init__(self):
        self.items = {}

    def create(self, plan, *, now=None):
        self.items[(plan.plan_id, plan.plan_item_id)] = plan
        return plan, True

    def get(self, plan_id, plan_item_id):
        return self.items.get((plan_id, plan_item_id))


class _Approvals:
    def __init__(self):
        self.commands = []

    def approve_and_enqueue(self, command, *, now=None):
        self.commands.append(command)
        return SimpleNamespace(id="job-001", status="queued"), True


def _service(
    *,
    classification=None,
    revision=3,
    period_layout="YYYY/MM",
    movable=True,
    clock=lambda: _NOW,
):
    documents = _Documents(classification, revision)
    targets = _Targets(period_layout=period_layout)
    connections = _Connections(drive=_Drive(movable=movable))
    plans = _Plans()
    approvals = _Approvals()
    service = DriveMovePlanService(
        owner_id=_OWNER,
        documents=documents,
        targets=targets,
        connections=connections,
        plans=plans,
        approvals=approvals,
        clock=clock,
    )
    return service, plans, approvals


def test_preview_uses_confirmed_classification_and_server_owned_destination():
    service, plans, _approvals = _service()

    preview = service.create_preview("doc-001", expected_revision=3)

    assert preview.to_dict()["target_path"] == [
        "Contas",
        "Energia",
        "2026",
        "10",
    ]
    assert preview.target_name == "Energia elétrica"
    assert preview.to_dict()["source_folder_id"] == _ROOT
    assert preview.source_folder_name == "Documentos de teste"
    assert plans.get(preview.plan.plan_id, preview.plan.plan_item_id) is preview.plan
    assert preview.plan.expected_source_folder_id == _ROOT


@pytest.mark.parametrize(
    "changes,expected_error",
    [
        ({"confirmed": False}, DriveMovePlanningError),
        ({"period": "2026-13"}, DriveMovePlanningError),
        ({"target_id": "missing"}, DriveMovePlanningError),
    ],
)
def test_preview_rejects_unconfirmed_or_non_deterministic_classification(
    changes, expected_error
):
    classification = {
        "confirmed": True,
        "category": "Contas",
        "target_id": "account-001",
        "period": "2026-10",
    }
    classification.update(changes)
    service, plans, _approvals = _service(classification=classification)

    with pytest.raises(expected_error):
        service.create_preview("doc-001", expected_revision=3)

    assert not plans.items


def test_preview_rejects_unsupported_target_layout_and_missing_drive_capability():
    layout_service, layout_plans, _ = _service(period_layout="MM/YYYY")
    with pytest.raises(DriveMovePlanningError, match="formato de pastas"):
        layout_service.create_preview("doc-001", expected_revision=3)
    assert not layout_plans.items

    capability_service, capability_plans, _ = _service(movable=False)
    with pytest.raises(DriveMovePlanningError, match="não pode mover"):
        capability_service.create_preview("doc-001", expected_revision=3)
    assert not capability_plans.items


def test_preview_rejects_stale_revision_and_invalid_expected_revision():
    service, _plans, _approvals = _service()
    with pytest.raises(DriveMovePlanConflict):
        service.create_preview("doc-001", expected_revision=2)
    with pytest.raises(DriveMovePlanningError):
        service.create_preview("doc-001", expected_revision=True)


def test_approval_requires_exact_plan_hash_and_enqueues_immutable_command():
    service, _plans, approvals = _service()
    preview = service.create_preview("doc-001", expected_revision=3)

    with pytest.raises(DriveMovePlanConflict):
        service.approve(
            preview.plan.plan_id,
            preview.plan.plan_item_id,
            expected_plan_hash="0" * 64,
        )
    result = service.approve(
        preview.plan.plan_id,
        preview.plan.plan_item_id,
        expected_plan_hash=preview.plan.plan_hash,
    )

    assert result == {
        "job_id": "job-001",
        "status": "queued",
        "created": True,
        "plan_id": preview.plan.plan_id,
        "plan_item_id": preview.plan.plan_item_id,
    }
    assert len(approvals.commands) == 1
    assert approvals.commands[0].target_path == preview.plan.target_path


class _Factory:
    def __init__(self, service):
        self.service = service

    def drive_move_plan_service(self, _principal):
        return self.service


def test_drive_move_routes_preview_approval_and_validate_payloads():
    service, _plans, _approvals = _service()
    app = FastAPI()
    app.include_router(
        create_drive_move_plan_router(
            _Factory(service),
            lambda _request: AuthenticatedPrincipal(owner_id=_OWNER),
        )
    )

    with TestClient(app) as client:
        bad_revision = client.post(
            "/api/documents/doc-001/drive-move-plan/preview",
            json={"expected_revision": True},
            headers={"Origin": "http://testserver"},
        )
        stale_revision = client.post(
            "/api/documents/doc-001/drive-move-plan/preview",
            json={"expected_revision": 2},
            headers={"Origin": "http://testserver"},
        )
        missing_document = client.post(
            "/api/documents/missing/drive-move-plan/preview",
            json={"expected_revision": 3},
            headers={"Origin": "http://testserver"},
        )
        preview_response = client.post(
            "/api/documents/doc-001/drive-move-plan/preview",
            json={"expected_revision": 3},
            headers={"Origin": "http://testserver"},
        )
        preview = preview_response.json()
        approval_response = client.post(
            f"/api/documents/drive-move-plans/{preview['plan_id']}/"
            f"{preview['plan_item_id']}/approve",
            json={"plan_hash": preview["plan_hash"]},
            headers={"Origin": "http://testserver"},
        )
        invalid_hash = client.post(
            f"/api/documents/drive-move-plans/{preview['plan_id']}/"
            f"{preview['plan_item_id']}/approve",
            json={"plan_hash": "not-a-hash"},
            headers={"Origin": "http://testserver"},
        )

    assert bad_revision.status_code == 422
    assert stale_revision.status_code == 409
    assert missing_document.status_code == 404
    assert preview_response.status_code == 200
    assert preview["target_path"] == ["Contas", "Energia", "2026", "10"]
    assert preview_response.headers["cache-control"] == "private, no-store"
    assert approval_response.status_code == 202
    assert approval_response.json()["status"] == "queued"
    assert approval_response.headers["cache-control"] == "private, no-store"
    assert invalid_hash.status_code == 422

    unavailable_service, _plans, _approvals = _service()
    unavailable_service.connections = _Connections(drive=_UnavailableDrive())
    unavailable_app = FastAPI()
    unavailable_app.include_router(
        create_drive_move_plan_router(
            _Factory(unavailable_service),
            lambda _request: AuthenticatedPrincipal(owner_id=_OWNER),
        )
    )
    with TestClient(unavailable_app) as client:
        unavailable = client.post(
            "/api/documents/doc-001/drive-move-plan/preview",
            json={"expected_revision": 3},
            headers={"Origin": "http://testserver"},
        )
    assert unavailable.status_code == 503
