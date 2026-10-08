from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.file_store import (
    BlobTooLarge,
    detect_supported_mime,
)
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.authentication import AuthenticatedPrincipal
from financial_interpreter.modules.documents.intake_routes import (
    create_document_intake_router,
)
from financial_interpreter.modules.documents.intake_service import (
    DocumentIntakeConflict,
    DocumentIntakeService,
)
from financial_interpreter.modules.documents.read_service import DocumentReadService

_OWNER_ID = UUID("a0a1a2a3-a4a5-46a7-88a9-000000000001")
_PDF = b"%PDF-1.4\nSynthetic bill\n%%EOF\n"


@dataclass
class Receipt:
    id: str
    status: str
    original_name: str
    document_id: str | None = None
    job_id: str | None = None
    storage_key: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    detected_mime: str | None = None
    created_at: datetime = datetime(2026, 10, 8, tzinfo=UTC)
    updated_at: datetime = datetime(2026, 10, 8, tzinfo=UTC)


@dataclass(frozen=True)
class StagedBlob:
    sha256: str
    size_bytes: int
    detected_mime: str
    storage_key: str


class MemoryReceiptRepository:
    def __init__(self):
        self.rows: dict[tuple[str, str], Receipt] = {}
        self.reserve_calls = 0
        self.next_job = 1

    def reserve(self, source_kind, idempotency_key, original_name):
        self.reserve_calls += 1
        key = (source_kind, idempotency_key)
        existing = self.rows.get(key)
        if existing is not None:
            if existing.original_name != original_name:
                raise DocumentIntakeConflict("A chave já foi usada com outro nome")
            return existing, False
        receipt = Receipt(str(uuid4()), "receiving", original_name)
        self.rows[key] = receipt
        return receipt, True

    def stage_and_enqueue(self, intake_id, blob):
        receipt = next(row for row in self.rows.values() if row.id == str(intake_id))
        if receipt.status != "receiving":
            if receipt.sha256 != blob.sha256 or receipt.size_bytes != blob.size_bytes:
                raise DocumentIntakeConflict(
                    "O recibo já está associado a outro arquivo"
                )
            return receipt, False
        receipt.status = "queued"
        receipt.storage_key = blob.storage_key
        receipt.sha256 = blob.sha256
        receipt.size_bytes = blob.size_bytes
        receipt.detected_mime = blob.detected_mime
        receipt.job_id = f"job-{self.next_job}"
        self.next_job += 1
        return receipt, True

    def get(self, intake_id):
        return next(
            (row for row in self.rows.values() if row.id == str(intake_id)), None
        )


class MemoryStagingStore:
    def __init__(self, *, max_bytes=20_000_000, failure=None):
        self.max_bytes = max_bytes
        self.failure = failure
        self.calls = 0
        self.blobs = {}

    def put_for_intake(self, source, *, intake_id):
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        content = source.read(self.max_bytes + 1)
        if len(content) > self.max_bytes:
            raise BlobTooLarge("conteúdo sintético ultrapassa o limite")
        mime = detect_supported_mime(content[:8192])
        digest = hashlib.sha256(content).hexdigest()
        blob = StagedBlob(
            digest,
            len(content),
            mime,
            f"oci-stage:synthetic/{intake_id}.blob",
        )
        previous = self.blobs.setdefault(str(intake_id), blob)
        if previous != blob:
            raise DocumentIntakeConflict("O mesmo id foi reutilizado com outro arquivo")
        return blob


class IntakeFactory:
    def __init__(self, *, max_bytes=20_000_000, failure=None):
        self.repository = MemoryReceiptRepository()
        self.staging = MemoryStagingStore(max_bytes=max_bytes, failure=failure)
        self.service = DocumentIntakeService(self.repository, self.staging)
        self.owners: list[UUID] = []

    def document_intake_service(self, principal):
        self.owners.append(principal.owner_id)
        return self.service


def _client(factory):
    app = FastAPI()
    app.include_router(
        create_document_intake_router(
            factory,
            lambda _request: AuthenticatedPrincipal(owner_id=_OWNER_ID),
        )
    )
    return TestClient(app)


def test_upload_is_idempotent_and_status_does_not_expose_staging_metadata():
    factory = IntakeFactory()
    with _client(factory) as client:
        response = client.post(
            "/api/document-intakes",
            params={"filename": "conta-sintetica.pdf"},
            headers={"Idempotency-Key": "upload:synthetic-1"},
            content=_PDF,
        )
        repeated = client.post(
            "/api/document-intakes",
            params={"filename": "conta-sintetica.pdf"},
            headers={"Idempotency-Key": "upload:synthetic-1"},
            content=_PDF,
        )
        conflicting = client.post(
            "/api/document-intakes",
            params={"filename": "conta-sintetica.pdf"},
            headers={"Idempotency-Key": "upload:synthetic-1"},
            content=b"%PDF-1.4\nDifferent synthetic document\n%%EOF\n",
        )
        status = client.get(f"/api/document-intakes/{response.json()['id']}")

    assert response.status_code == 202
    assert response.json()["status"] == "queued"
    assert response.json()["deduplicated"] is False
    assert repeated.status_code == 202
    assert repeated.json()["id"] == response.json()["id"]
    assert repeated.json()["deduplicated"] is True
    assert conflicting.status_code == 409
    assert "outro arquivo" in conflicting.json()["detail"]
    assert status.status_code == 200
    assert status.json()["status"] == "queued"
    assert "storage_key" not in status.json()
    assert "sha256" not in status.json()
    assert factory.staging.calls == 1
    assert factory.owners == [_OWNER_ID, _OWNER_ID, _OWNER_ID, _OWNER_ID]


def test_upload_rejects_oversized_body_before_reserving_intake():
    factory = IntakeFactory(max_bytes=4)
    with _client(factory) as client:
        response = client.post(
            "/api/document-intakes",
            params={"filename": "large.pdf"},
            headers={"Idempotency-Key": "upload:too-large"},
            content=b"12345",
        )

    assert response.status_code == 413
    assert factory.repository.reserve_calls == 0
    assert factory.staging.calls == 0


def test_uncertain_staging_failure_returns_retryable_sanitized_error():
    factory = IntakeFactory(failure=RuntimeError("synthetic secret response"))
    with _client(factory) as client:
        response = client.post(
            "/api/document-intakes",
            params={"filename": "conta-sintetica.pdf"},
            headers={"Idempotency-Key": "upload:retryable"},
            content=_PDF,
        )

    assert response.status_code == 503
    assert "synthetic secret response" not in response.text
    assert "mesma chave de idempotência" in response.json()["detail"]
    assert factory.repository.reserve_calls == 1


def test_intake_status_is_not_found_when_receipt_is_outside_owner_scope():
    factory = IntakeFactory()
    with _client(factory) as client:
        response = client.get(f"/api/document-intakes/{uuid4()}")

    assert response.status_code == 404


def test_web_mount_requires_auth_and_reports_upload_capability():
    class Verifier:
        def verify(self, _token):
            return AuthenticatedPrincipal(owner_id=_OWNER_ID)

    class ReadRepository:
        def is_ready(self):
            return True

        def is_grouping_ready(self):
            return True

        def list_documents(self, **_options):
            return {"items": [], "total": 0}

        def summary(self):
            return {"total": 0, "pending": 0}

        def get_document(self, _document_id):
            return None

    class ReadFactory:
        def document_read_service(self, _principal):
            return DocumentReadService(ReadRepository())

    factory = IntakeFactory()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        settings = Settings(
            database_path=root / "financial.sqlite3",
            documents_database_path=root / "documents.sqlite3",
        )
        with patch(
            "financial_interpreter.api.app.Settings.from_env", return_value=settings
        ):
            app = create_app(
                store=TransactionStore(settings.database_path),
                secret_store=MemorySecretStore(),
                finance_service_factory=object(),
                document_intake_service_factory=factory,
                document_read_service_factory=ReadFactory(),
                auth_verifier=Verifier(),
            )
        with TestClient(app) as client:
            unauthorized = client.get("/api/documents/status")
            status = client.get(
                "/api/documents/status",
                headers={"Authorization": "Bearer synthetic-token"},
            )
            upload = client.post(
                "/api/document-intakes",
                params={"filename": "conta-sintetica.pdf"},
                headers={
                    "Authorization": "Bearer synthetic-token",
                    "Idempotency-Key": "web:synthetic-1",
                },
                content=_PDF,
            )

    assert unauthorized.status_code == 401
    assert status.status_code == 200
    assert status.json()["storage_mode"] == "hosted"
    assert status.json()["uploads_enabled"] is True
    assert upload.status_code == 202
    assert factory.owners == [_OWNER_ID]
