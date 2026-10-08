from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.connectors.extraction.local_documents import ExtractionResult
from financial_interpreter.infrastructure.file_store import BlobStoreError, StoredBlob
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.postgres.document_classification_factory import (
    PostgresDocumentClassificationServiceFactory,
)
from financial_interpreter.infrastructure.postgres.document_group_factory import (
    PostgresDocumentGroupServiceFactory,
)
from financial_interpreter.infrastructure.postgres.document_read_factory import (
    PostgresDocumentReadServiceFactory,
)
from financial_interpreter.infrastructure.postgres.document_reads import (
    PostgresDocumentReadRepository,
    PostgresDocumentRepository,
)
from financial_interpreter.infrastructure.postgres.document_service_factory import (
    PostgresDocumentServiceFactory,
)
from financial_interpreter.infrastructure.postgres.document_target_factory import (
    PostgresDocumentTargetServiceFactory,
)
from financial_interpreter.infrastructure.postgres.document_targets import (
    PostgresDocumentTargetRepository,
)
from financial_interpreter.infrastructure.postgres.drive_blob_store import (
    PostgresDriveBlobStoreFactory,
)
from financial_interpreter.infrastructure.postgres.session import PostgresDatabase
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.authentication import AuthenticatedPrincipal
from financial_interpreter.modules.documents.errors import DocumentRevisionConflict
from financial_interpreter.modules.documents.service import DocumentService
from financial_interpreter.modules.documents.target_errors import (
    RuleNotFound,
    RuleRevisionConflict,
)
from financial_interpreter.modules.documents.targets import DocumentTargetService

pytestmark = pytest.mark.integration


def test_document_read_repository_returns_only_owner_scoped_metadata():
    database = _documents_database()
    owner_a, owner_b = uuid4(), uuid4()
    document_id = f"fi-document-read-{uuid4().hex}"
    target_id = f"fi-document-target-{uuid4().hex}"
    records = []
    try:
        records.append(
            _seed_document(database, owner_a, document_id, target_id, confirmed=False)
        )
        records.append(
            _seed_document(database, owner_b, document_id, target_id, confirmed=True)
        )
        owner_a_repository = PostgresDocumentReadRepository(database, owner_a)
        owner_b_repository = PostgresDocumentReadRepository(database, owner_b)

        first = owner_a_repository.get(document_id)
        second = owner_b_repository.get(document_id)

        assert owner_a_repository.is_ready()
        assert owner_a_repository.is_grouping_ready()
        assert first is not None and second is not None
        assert first["sha256"] == records[0]["sha256"]
        assert second["sha256"] == records[1]["sha256"]
        assert first["classification"]["period"] == "2026-09"
        assert second["classification"]["period"] == "2026-08"
        assert first["source_count"] == second["source_count"] == 1
        assert first["extracted_fields"] == [
            {"field_key": "amount", "normalized_value": "154.20"}
        ]
        assert first["decision"]["approval_kind"] == "human"
        assert first["bill_payment_groups"] == []
        assert owner_a_repository.summary() == {"total": 1, "pending": 1}
        assert owner_b_repository.summary() == {"total": 1, "pending": 0}
        assert [item["id"] for item in owner_a_repository.list()] == [document_id]
        assert [item["id"] for item in owner_b_repository.list()] == [document_id]
        assert owner_a_repository.target_matches_category(target_id, "Contas")
        assert not owner_a_repository.target_matches_category(
            target_id, "Notas fiscais"
        )
        assert owner_b_repository.target_matches_category(target_id, "Notas fiscais")
    finally:
        for owner, record in zip((owner_a, owner_b), records):
            _remove_document(database, owner, document_id, target_id, record)


def test_document_ingest_repository_is_idempotent_and_owner_scoped():
    database = _documents_database()
    owner_id, other_owner_id = uuid4(), uuid4()
    blob, extraction = _synthetic_upload()
    digest = blob.sha256
    repository = PostgresDocumentRepository(database, owner_id)
    document_id = None
    source_key = f"document-intake:{uuid4()}"
    try:
        first = repository.record_upload(
            blob,
            "conta-sintetica.pdf",
            extraction,
            source_kind="telegram",
            external_key=source_key,
        )
        document_id = first["id"]
        second = repository.record_upload(
            blob,
            "conta-sintetica.pdf",
            extraction,
            source_kind="telegram",
            external_key=source_key,
        )

        assert first["duplicate"] is False
        assert second["duplicate"] is True
        assert second["id"] == first["id"]
        assert second["source_count"] == 1
        assert first["classification"]["category"] == "Contas"
        assert first["classification"]["period"] == "2026-09"
        assert first["classification"]["confirmed"] is False
        assert first["extracted_fields"]
        assert repository.summary() == {"total": 1, "pending": 1}
        assert (
            PostgresDocumentReadRepository(database, other_owner_id).get(document_id)
            is None
        )
        with database.owner_transaction(owner_id) as connection:
            assert connection.execute(
                """SELECT source_kind,external_key
                   FROM docstore.document_sources WHERE owner_id=%s AND document_id=%s""",
                (owner_id, document_id),
            ).fetchone() == ("telegram", source_key)
            assert (
                connection.execute(
                    """SELECT count(*) FROM docstore.audit_events
                   WHERE entity_type='document' AND entity_id=%s""",
                    (document_id,),
                ).fetchone()[0]
                == 1
            )
    finally:
        if document_id is not None:
            _remove_ingested_document(database, owner_id, document_id)
    with database.owner_transaction(owner_id) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM docstore.document_blobs WHERE sha256=%s",
                (digest,),
            ).fetchone()[0]
            == 0
        )


def test_document_service_factory_composes_owner_scoped_postgres_and_blob_store(
    monkeypatch,
):
    database = _documents_database()
    owner_id, other_owner_id = uuid4(), uuid4()
    source_bytes = b"%PDF-1.4\nsynthetic document"
    digest = hashlib.sha256(source_bytes).hexdigest()
    blob = StoredBlob(
        sha256=digest,
        size_bytes=len(source_bytes),
        detected_mime="application/pdf",
        storage_key=f"synthetic/{digest}",
        path=Path(f"/tmp/{digest}.pdf"),
        created=True,
    )
    extraction = ExtractionResult(
        status="succeeded",
        fields=(
            {"field_key": "document_type", "normalized_value": "bill"},
            {"field_key": "category", "normalized_value": "Contas"},
            {"field_key": "issuer.name", "normalized_value": "Energia sintética"},
            {"field_key": "competence", "normalized_value": "2026-09"},
            {"field_key": "amount", "normalized_value": "154.20"},
        ),
    )

    class SyntheticBlobStore:
        def put(self, source):
            assert source.read() == source_bytes
            return blob

        def open_verified(self, storage_key, expected_sha256, expected_size):
            assert storage_key == blob.storage_key
            assert expected_sha256 == digest
            assert expected_size == len(source_bytes)
            return io.BytesIO(source_bytes)

    class SyntheticBlobStores:
        def __init__(self):
            self.owners = []
            self.store = SyntheticBlobStore()

        def for_principal(self, principal):
            self.owners.append(principal.owner_id)
            return self.store

    blob_stores = SyntheticBlobStores()
    monkeypatch.setattr(
        "financial_interpreter.modules.documents.service.extract_local_document",
        lambda _path, _mime: extraction,
    )
    factory = PostgresDocumentServiceFactory(database, blob_stores)
    owner = AuthenticatedPrincipal(owner_id)
    other_owner = AuthenticatedPrincipal(other_owner_id)
    service = factory.document_service(owner)
    other_service = factory.document_service(other_owner)
    document_id = None

    try:
        assert isinstance(service, DocumentService)
        assert service.is_ready()
        uploaded = service.receive(io.BytesIO(source_bytes), "energia.pdf")
        document_id = uploaded["id"]

        assert uploaded["duplicate"] is False
        assert uploaded["classification"]["period"] == "2026-09"
        assert uploaded["classification"]["amount"] == "154.20"
        assert service.get_document(document_id) is not None
        assert other_service.get_document(document_id) is None
        assert blob_stores.owners == [owner_id, other_owner_id]
    finally:
        if document_id:
            _remove_ingested_document(database, owner_id, document_id)
    with database.owner_transaction(owner_id) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM docstore.document_blobs WHERE sha256=%s",
                (digest,),
            ).fetchone()[0]
            == 0
        )


def test_hosted_drive_blob_resolution_is_lazy_and_fails_closed_without_connection():
    database = _documents_database()
    owner_id = uuid4()

    class UnexpectedSecrets:
        def __init__(self):
            self.calls = 0

        def get(self, _secret_ocid):
            self.calls += 1
            raise AssertionError(
                "Vault must not be read without a configured connection"
            )

    class UnexpectedClients:
        def __init__(self):
            self.calls = 0

        def create(self, *_args, **_kwargs):
            self.calls += 1
            raise AssertionError(
                "Google must not be called without a configured connection"
            )

    secrets = UnexpectedSecrets()
    clients = UnexpectedClients()
    blob_stores = PostgresDriveBlobStoreFactory(database, secrets, clients=clients)
    service = PostgresDocumentServiceFactory(database, blob_stores).document_service(
        AuthenticatedPrincipal(owner_id)
    )

    assert service.summary() == {"total": 0, "pending": 0}
    assert secrets.calls == 0
    assert clients.calls == 0

    with pytest.raises(BlobStoreError, match="Configure uma conexão Drive"):
        service.blobs.put(io.BytesIO(b"synthetic pdf bytes"))

    assert secrets.calls == 0
    assert clients.calls == 0


def test_document_classification_uses_revision_conflict_and_human_approval():
    database = _documents_database()
    owner_id = uuid4()
    blob, extraction = _synthetic_upload()
    repository = PostgresDocumentRepository(database, owner_id)
    document_id = None
    try:
        received = repository.record_upload(blob, "conta-sintetica.pdf", extraction)
        document_id = received["id"]
        suggestion = {
            "status": "selected",
            "ruleset_hash": "a" * 64,
            "selected": {
                "target_id": "",
                "category": "Contas",
                "document_type": "bill",
                "period": "2026-09",
                "period_field": "competence",
                "destination_preview": ["Contas", "Energia sintética", "2026", "09"],
                "rule_ids": ["synthetic-rule"],
                "rule_versions": [1],
                "strong_identity": True,
            },
            "candidates": [
                {
                    "rule_id": "synthetic-rule",
                    "rule_name": "Energia sintética",
                    "rule_version": 1,
                    "decision": "match",
                }
            ],
        }
        reviewed = repository.update_classification(
            document_id,
            1,
            {
                "document_type": "bill",
                "category": "Contas",
                "target_name": "Energia sintética",
                "target_id": "",
                "period": "2026-09",
                "amount": "R$ 154,90",
            },
            rule_suggestion=suggestion,
        )

        assert reviewed["revision"] == 2
        assert reviewed["classification"]["amount"] == "154.90"
        assert reviewed["classification"]["competence"] == "2026-09"
        assert reviewed["classification"]["confirmed"] is True
        assert reviewed["field_origins"]["amount"]["method"] == "manual"
        assert reviewed["decision"]["approval_kind"] == "human"
        assert reviewed["decision"]["result"]["suggestion_applied"] is True
        assert reviewed["decision"]["result"]["rule_suggestion"]["selected"][
            "rule_ids"
        ] == ["synthetic-rule"]
        with pytest.raises(DocumentRevisionConflict):
            repository.update_classification(
                document_id,
                1,
                {
                    "document_type": "bill",
                    "category": "Contas",
                    "target_name": "Energia sintética",
                    "target_id": "",
                    "period": "2026-09",
                    "amount": "999,99",
                },
            )
        current = repository.get(document_id)
        assert current is not None
        assert current["revision"] == 2
        assert current["classification"]["amount"] == "154.90"
        with database.owner_transaction(owner_id) as connection:
            audit = connection.execute(
                """SELECT before_revision,after_revision FROM docstore.audit_events
                   WHERE entity_id=%s AND event_type='classification_revised'""",
                (document_id,),
            ).fetchone()
            assert audit == (1, 2)
    finally:
        if document_id is not None:
            _remove_ingested_document(database, owner_id, document_id)
    with database.owner_transaction(owner_id) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM docstore.document_blobs WHERE sha256=%s",
                (blob.sha256,),
            ).fetchone()[0]
            == 0
        )


def test_document_target_service_uses_owner_scoped_versioned_postgres_repository():
    database = _documents_database()
    owner_id, other_owner_id = uuid4(), uuid4()
    service = DocumentTargetService(
        PostgresDocumentTargetRepository(database, owner_id)
    )
    other_owner_service = DocumentTargetService(
        PostgresDocumentTargetRepository(database, other_owner_id)
    )
    created_ids: list[tuple[object, str]] = []
    try:
        target = service.create_target(
            "account", "Energia sintética", "Energia sintética", "Contas"
        )
        created_ids.append((owner_id, target["id"]))
        other_owner_target = other_owner_service.create_target(
            "account", "Energia sintética", "Energia sintética", "Contas"
        )
        created_ids.append((other_owner_id, other_owner_target["id"]))

        assert target["revision"] == 1
        assert target["destination_version"] == 1
        assert target["destination_sample"] == [
            "Documentos",
            "Contas",
            "Energia sintética",
            "AAAA",
            "MM",
        ]
        assert [item["id"] for item in service.list_targets("account")] == [
            target["id"]
        ]
        assert [item["id"] for item in other_owner_service.list_targets("account")] == [
            other_owner_target["id"]
        ]

        with pytest.raises(ValueError, match="compartilhamento"):
            service.create_target(
                "account", "Energia alternativa", "ENERGIA SINTÉTICA", "Contas"
            )
        shared = service.create_target(
            "account",
            "Energia alternativa",
            "ENERGIA SINTÉTICA",
            "Contas",
            allow_shared_destination=True,
        )
        created_ids.append((owner_id, shared["id"]))

        updated = service.update_target(
            target["id"],
            kind="account",
            expected_revision=1,
            name="Energia · Apartamento",
            folder_label="Energia apartamento",
            category="Contas",
            active=True,
        )
        assert updated["revision"] == 2
        assert updated["destination_version"] == 2
        assert updated["folder_label"] == "Energia apartamento"
        with database.owner_transaction(owner_id) as connection:
            versions = connection.execute(
                """SELECT version,folder_label,is_current
                   FROM docstore.document_target_destinations
                   WHERE owner_id=%s AND target_id=%s ORDER BY version""",
                (owner_id, target["id"]),
            ).fetchall()
        assert versions == [
            (1, "Energia sintética", False),
            (2, "Energia apartamento", True),
        ]

        with pytest.raises(RuleRevisionConflict):
            service.update_target(
                target["id"],
                kind="account",
                expected_revision=1,
                name="Energia antiga",
                folder_label="Energia antiga",
                category="Contas",
                active=True,
            )
        with pytest.raises(RuleNotFound):
            other_owner_service.update_target(
                target["id"],
                kind="account",
                expected_revision=2,
                name="Acesso cruzado",
                folder_label="Acesso cruzado",
                category="Contas",
                active=True,
            )
        assert service.list_targets("account")[0]["revision"] == 2
    finally:
        for owner, target_id in created_ids:
            with database.owner_transaction(owner) as connection:
                connection.execute(
                    """DELETE FROM docstore.document_target_destinations
                       WHERE owner_id=%s AND target_id=%s""",
                    (owner, target_id),
                )
                connection.execute(
                    "DELETE FROM docstore.document_targets WHERE owner_id=%s AND id=%s",
                    (owner, target_id),
                )


def test_request_scoped_document_groups_are_owner_scoped_and_revisioned():
    database = _documents_database()
    owner_id, other_owner_id = uuid4(), uuid4()
    target_id = str(uuid4())
    bill_id = str(uuid4())
    receipt_id = str(uuid4())
    second_receipt_id = str(uuid4())
    target_name = "Energia sintética"
    now = "2026-10-08T12:00:00+00:00"
    read_documents: list[tuple[object, str, str, dict]] = []
    try:
        with database.owner_transaction(owner_id) as connection:
            connection.execute(
                """INSERT INTO docstore.document_targets
                   (owner_id,id,target_kind,name,category,created_at,updated_at)
                   VALUES (%s,%s,'account',%s,'Contas',%s,%s)""",
                (owner_id, target_id, target_name, now, now),
            )
        for document_id, document_type in (
            (bill_id, "bill"),
            (receipt_id, "payment_receipt"),
            (second_receipt_id, "payment_receipt"),
        ):
            record = _seed_document(
                database,
                owner_id,
                document_id,
                target_id,
                confirmed=True,
                target_name=target_name,
                category="Contas",
                target_kind="account",
                document_type=document_type,
                period="2026-09",
                insert_target=False,
            )
            read_documents.append((owner_id, document_id, target_id, record))
    except Exception:
        _remove_document_groups(
            database, owner_id, (bill_id, receipt_id, second_receipt_id)
        )
        for _, document_id, document_target_id, record in read_documents:
            _remove_document(
                database, owner_id, document_id, document_target_id, record
            )
        with database.owner_transaction(owner_id) as connection:
            connection.execute(
                "DELETE FROM docstore.document_targets WHERE owner_id=%s AND id=%s",
                (owner_id, target_id),
            )
        raise

    owner_services = {
        "synthetic-owner-token": AuthenticatedPrincipal(owner_id),
        "synthetic-other-token": AuthenticatedPrincipal(other_owner_id),
    }

    class Verifier:
        def verify(self, token):
            if token not in owner_services:
                raise ValueError("Invalid synthetic token")
            return owner_services[token]

    try:
        with TemporaryDirectory(
            prefix="financial-interpreter-doc-group-api-"
        ) as app_root:
            settings = Settings(
                database_path=Path(app_root) / "finance.sqlite3",
                documents_database_path=Path(app_root) / "documents.sqlite3",
                documents_root=Path(app_root) / "document-blobs",
            )
            with patch(
                "financial_interpreter.api.app.Settings.from_env", return_value=settings
            ):
                app = create_app(
                    store=TransactionStore(settings.database_path),
                    secret_store=MemorySecretStore(),
                    auth_verifier=Verifier(),
                    finance_service_factory=object(),
                    document_classification_service_factory=(
                        PostgresDocumentClassificationServiceFactory(database)
                    ),
                    document_group_service_factory=(
                        PostgresDocumentGroupServiceFactory(database)
                    ),
                    document_read_service_factory=(
                        PostgresDocumentReadServiceFactory(database)
                    ),
                )

            owner_headers = {"Authorization": "Bearer synthetic-owner-token"}
            other_headers = {"Authorization": "Bearer synthetic-other-token"}
            with TestClient(app) as client:
                status = client.get(
                    "/api/documents/status", headers=owner_headers
                ).json()
                assert status["grouping_ready"] is True
                assert (
                    client.post(
                        f"/api/documents/{bill_id}/payment-groups", json={}
                    ).status_code
                    == 401
                )

                group_response = client.post(
                    f"/api/documents/{bill_id}/payment-groups",
                    headers=owner_headers,
                    json={
                        "related_document_id": receipt_id,
                        "expected_revision": 1,
                        "related_expected_revision": 1,
                        "confirm": True,
                    },
                )
                assert group_response.status_code == 200, group_response.text
                group = group_response.json()
                assert group["revision"] == 1
                assert {item["role"] for item in group["members"]} == {
                    "bill",
                    "payment_receipt",
                }
                group_id = group["id"]

                conflicting_classification = client.patch(
                    f"/api/documents/{bill_id}/classification",
                    headers=owner_headers,
                    json={
                        "document_type": "bill",
                        "category": "Contas",
                        "target_name": target_name,
                        "target_id": target_id,
                        "period": "2026-10",
                        "amount": "154,90",
                        "expected_revision": 1,
                    },
                )
                assert conflicting_classification.status_code == 409

                added = client.post(
                    f"/api/documents/{bill_id}/payment-groups/{group_id}/members",
                    headers=owner_headers,
                    json={
                        "related_document_id": second_receipt_id,
                        "expected_revision": 1,
                        "related_expected_revision": 1,
                        "expected_group_revision": 1,
                        "confirm": True,
                    },
                )
                assert added.status_code == 200, added.text
                assert added.json()["revision"] == 2
                assert len(added.json()["members"]) == 3

                stale_group = client.post(
                    f"/api/documents/{bill_id}/payment-groups/{group_id}/members",
                    headers=owner_headers,
                    json={
                        "related_document_id": second_receipt_id,
                        "expected_revision": 1,
                        "related_expected_revision": 1,
                        "expected_group_revision": 1,
                        "confirm": True,
                    },
                )
                assert stale_group.status_code == 409

                removed = client.request(
                    "DELETE",
                    f"/api/documents/{bill_id}/payment-groups/{group_id}/members/{second_receipt_id}",
                    headers=owner_headers,
                    json={"expected_group_revision": 2},
                )
                assert removed.status_code == 200, removed.text
                assert removed.json()["revision"] == 3
                assert len(removed.json()["members"]) == 2

                duplicate_membership = client.post(
                    f"/api/documents/{bill_id}/payment-groups",
                    headers=owner_headers,
                    json={
                        "related_document_id": second_receipt_id,
                        "expected_revision": 1,
                        "related_expected_revision": 1,
                        "confirm": True,
                    },
                )
                assert duplicate_membership.status_code == 409
                cross_owner_group = client.post(
                    f"/api/documents/{bill_id}/payment-groups",
                    headers=other_headers,
                    json={
                        "related_document_id": receipt_id,
                        "expected_revision": 1,
                        "related_expected_revision": 1,
                        "confirm": True,
                    },
                )
                assert cross_owner_group.status_code == 404
                assert (
                    client.get(
                        f"/api/documents/{bill_id}", headers=other_headers
                    ).status_code
                    == 404
                )

                with database.owner_transaction(owner_id) as connection:
                    events = connection.execute(
                        """SELECT event_type,before_revision,after_revision
                           FROM docstore.audit_events
                           WHERE owner_id=%s AND entity_type='document_group'
                             AND entity_id=%s ORDER BY after_revision""",
                        (owner_id, group_id),
                    ).fetchall()
                    removed_at = connection.execute(
                        """SELECT removed_at FROM docstore.document_group_members
                           WHERE owner_id=%s AND group_id=%s AND document_id=%s""",
                        (owner_id, group_id, second_receipt_id),
                    ).fetchone()[0]
                assert [(row[0], row[1], row[2]) for row in events] == [
                    ("bill_payment_group_created", 0, 1),
                    ("bill_payment_member_added", 1, 2),
                    ("bill_payment_member_removed", 2, 3),
                ]
                assert removed_at
    finally:
        _remove_document_groups(
            database, owner_id, (bill_id, receipt_id, second_receipt_id)
        )
        for _, document_id, document_target_id, record in read_documents:
            _remove_document(
                database, owner_id, document_id, document_target_id, record
            )


def test_request_scoped_document_target_api_uses_authenticated_postgres_owner():
    database = _documents_database()
    owner_id, other_owner_id = uuid4(), uuid4()
    owner_services = {
        "synthetic-owner-token": AuthenticatedPrincipal(owner_id),
        "synthetic-other-token": AuthenticatedPrincipal(other_owner_id),
    }

    class Verifier:
        def verify(self, token):
            if token not in owner_services:
                raise ValueError("Invalid synthetic token")
            return owner_services[token]

    target_ids: list[tuple[object, str]] = []
    rule_ids: list[tuple[object, str]] = []
    read_documents: list[tuple[object, str, str, dict]] = []
    owner_only_document_id = f"fi-document-api-private-{uuid4().hex}"
    owner_only_target_id = str(uuid4())
    try:
        for owner in (owner_id, other_owner_id):
            target = DocumentTargetService(
                PostgresDocumentTargetRepository(database, owner)
            ).create_target(
                "account", "Conta sintética", f"Pasta {owner.hex[:8]}", "Contas"
            )
            assert target["drive_configured"] is False
            target_ids.append((owner, target["id"]))

        document_id = f"fi-document-api-{uuid4().hex}"
        read_target_id = str(uuid4())
        for owner, confirmed in ((owner_id, False), (other_owner_id, True)):
            record = _seed_document(
                database,
                owner,
                document_id,
                read_target_id,
                confirmed=confirmed,
            )
            read_documents.append((owner, document_id, read_target_id, record))
        owner_only_record = _seed_document(
            database,
            owner_id,
            owner_only_document_id,
            owner_only_target_id,
            confirmed=False,
            target_name="Água sintética",
        )
        read_documents.append(
            (owner_id, owner_only_document_id, owner_only_target_id, owner_only_record)
        )

        with TemporaryDirectory(prefix="financial-interpreter-doc-api-") as app_root:
            settings = Settings(
                database_path=Path(app_root) / "finance.sqlite3",
                documents_database_path=Path(app_root) / "documents.sqlite3",
                documents_root=Path(app_root) / "document-blobs",
            )
            with patch(
                "financial_interpreter.api.app.Settings.from_env", return_value=settings
            ):
                app = create_app(
                    store=TransactionStore(settings.database_path),
                    secret_store=MemorySecretStore(),
                    auth_verifier=Verifier(),
                    finance_service_factory=object(),
                    document_target_service_factory=(
                        PostgresDocumentTargetServiceFactory(database)
                    ),
                    document_classification_service_factory=(
                        PostgresDocumentClassificationServiceFactory(database)
                    ),
                    document_read_service_factory=(
                        PostgresDocumentReadServiceFactory(database)
                    ),
                )

            with TestClient(app) as client:
                assert (
                    client.get("/api/documents/configuration/status").status_code == 401
                )
                owner_headers = {"Authorization": "Bearer synthetic-owner-token"}
                other_headers = {"Authorization": "Bearer synthetic-other-token"}
                assert (
                    client.get(
                        "/api/documents/configuration/status", headers=owner_headers
                    ).json()["ready"]
                    is True
                )
                status = client.get(
                    "/api/documents/status", headers=owner_headers
                ).json()
                assert status["ready"] is True
                assert status["storage_mode"] == "hosted"
                assert status["uploads_enabled"] is False
                assert status["classification_enabled"] is True
                assert status["content_available"] is False
                assert status["rule_execution_enabled"] is False
                assert status["drive_test_enabled"] is False
                assert status["grouping_ready"] is False
                assert client.get("/api/documents/status").status_code == 401
                assert (
                    client.patch(
                        f"/api/documents/{document_id}/classification",
                        json={},
                    ).status_code
                    == 401
                )

                owner_page = client.get(
                    "/api/documents?limit=100&offset=0", headers=owner_headers
                ).json()
                other_page = client.get(
                    "/api/documents?limit=100&offset=0", headers=other_headers
                ).json()
                assert {item["id"] for item in owner_page["items"]} == {
                    document_id,
                    owner_only_document_id,
                }
                assert [item["id"] for item in other_page["items"]] == [document_id]
                assert owner_page["items"][0]["classification"]["category"] == "Contas"
                assert (
                    other_page["items"][0]["classification"]["category"]
                    == "Notas fiscais"
                )
                detail = client.get(
                    f"/api/documents/{document_id}", headers=owner_headers
                ).json()
                assert detail["content_url"] is None
                assert "storage_key" not in detail
                assert (
                    client.get(
                        f"/api/documents/{document_id}", headers=other_headers
                    ).json()["classification"]["category"]
                    == "Notas fiscais"
                )

                classification_payload = {
                    "document_type": "bill",
                    "category": "Contas",
                    "target_name": "Energia revisada",
                    "target_id": read_target_id,
                    "period": "2026-09",
                    "amount": "154,90",
                    "expected_revision": 1,
                }
                revised = client.patch(
                    f"/api/documents/{document_id}/classification",
                    headers=owner_headers,
                    json=classification_payload,
                )
                assert revised.status_code == 200, revised.text
                revised_item = revised.json()
                assert revised_item["revision"] == 2
                assert revised_item["classification"]["confirmed"] is True
                assert (
                    revised_item["classification"]["target_name"] == "Energia revisada"
                )
                assert revised_item["content_url"] is None
                assert "storage_key" not in revised_item

                other_owner_document = client.get(
                    f"/api/documents/{document_id}", headers=other_headers
                ).json()
                assert other_owner_document["revision"] == 1
                assert (
                    other_owner_document["classification"]["category"]
                    == "Notas fiscais"
                )
                stale = client.patch(
                    f"/api/documents/{document_id}/classification",
                    headers=owner_headers,
                    json=classification_payload,
                )
                assert stale.status_code == 409
                cross_owner = client.patch(
                    f"/api/documents/{owner_only_document_id}/classification",
                    headers=other_headers,
                    json={**classification_payload, "target_id": ""},
                )
                assert cross_owner.status_code == 404

                owner_items = client.get(
                    "/api/documents/accounts", headers=owner_headers
                ).json()["items"]
                other_items = client.get(
                    "/api/documents/accounts", headers=other_headers
                ).json()["items"]
                assert {item["id"] for item in owner_items} == {
                    target_ids[0][1],
                    read_target_id,
                    owner_only_target_id,
                }
                assert {item["id"] for item in other_items} == {target_ids[1][1]}

                response = client.patch(
                    f"/api/documents/accounts/{target_ids[0][1]}",
                    headers=other_headers,
                    json={
                        "name": "Acesso cruzado",
                        "category": "Contas",
                        "folder_label": "Acesso cruzado",
                        "active": True,
                        "expected_revision": 1,
                    },
                )
                assert response.status_code == 404
                assert (
                    client.get(
                        "/api/documents/status", headers=owner_headers
                    ).status_code
                    == 200
                )

                response = client.post(
                    "/api/documents/accounts",
                    headers=owner_headers,
                    json={
                        "name": "Internet sintética",
                        "category": "Contas",
                        "folder_label": "Internet sintética",
                    },
                )
                assert response.status_code == 201
                created = response.json()
                target_ids.append((owner_id, created["id"]))
                assert created["destination_version"] == 1

                draft = {
                    "schema_version": 1,
                    "name": "Energia · classificação sintética",
                    "document_types": ["bill"],
                    "any_of": [
                        {
                            "all_of": [
                                {
                                    "field": "issuer.name",
                                    "op": "eq",
                                    "value": "Companhia sintética",
                                }
                            ]
                        }
                    ],
                    "actions": {
                        "account_id": target_ids[0][1],
                        "document_category": "Contas",
                    },
                    "period_strategy": {
                        "kind": "explicit_field",
                        "field": "competence",
                    },
                    "automatic_archive": False,
                    "example_document_ids": [str(uuid4())],
                }
                response = client.post(
                    "/api/documents/rules",
                    headers=owner_headers,
                    json=draft,
                )
                assert response.status_code == 201
                saved_rule = response.json()
                rule_ids.append((owner_id, saved_rule["id"]))
                assert saved_rule["revision"] == 1
                assert saved_rule["current_version"] == 0
                assert saved_rule["enabled"] is False
                assert saved_rule["draft"]["name"] == draft["name"]
                assert (
                    client.get("/api/documents/rules", headers=other_headers).json()[
                        "items"
                    ]
                    == []
                )

                draft["name"] = "Energia · rascunho revisado"
                response = client.put(
                    f"/api/documents/rules/{saved_rule['id']}",
                    headers=owner_headers,
                    json={"expected_revision": 1, "rule": draft},
                )
                assert response.status_code == 200
                assert response.json()["revision"] == 2
                stale = client.put(
                    f"/api/documents/rules/{saved_rule['id']}",
                    headers=owner_headers,
                    json={"expected_revision": 1, "rule": draft},
                )
                assert stale.status_code == 409
                cross_owner = client.put(
                    f"/api/documents/rules/{saved_rule['id']}",
                    headers=other_headers,
                    json={"expected_revision": 2, "rule": draft},
                )
                assert cross_owner.status_code == 404
                assert (
                    client.post(
                        f"/api/documents/rules/{saved_rule['id']}/test",
                        headers=owner_headers,
                        json={},
                    ).status_code
                    == 503
                )
    finally:
        for owner, rule_id in rule_ids:
            with database.owner_transaction(owner) as connection:
                connection.execute(
                    """DELETE FROM docstore.document_rule_drafts
                       WHERE owner_id=%s AND rule_id=%s""",
                    (owner, rule_id),
                )
                connection.execute(
                    "DELETE FROM docstore.document_rules WHERE owner_id=%s AND id=%s",
                    (owner, rule_id),
                )
        for owner, document_id, target_id, record in read_documents:
            _remove_document(database, owner, document_id, target_id, record)
        for owner, target_id in target_ids:
            with database.owner_transaction(owner) as connection:
                connection.execute(
                    """DELETE FROM docstore.document_target_destinations
                       WHERE owner_id=%s AND target_id=%s""",
                    (owner, target_id),
                )
                connection.execute(
                    "DELETE FROM docstore.document_targets WHERE owner_id=%s AND id=%s",
                    (owner, target_id),
                )


def _synthetic_upload() -> tuple[StoredBlob, ExtractionResult]:
    digest = uuid4().hex * 2
    blob = StoredBlob(
        sha256=digest,
        size_bytes=123,
        detected_mime="application/pdf",
        storage_key=f"synthetic/{digest}",
        path=Path(f"/tmp/{digest}.pdf"),
        created=True,
    )
    extraction = ExtractionResult(
        status="succeeded",
        fields=(
            {"field_key": "document_type", "normalized_value": "bill"},
            {"field_key": "category", "normalized_value": "Contas"},
            {"field_key": "issuer.name", "normalized_value": "Energia sintética"},
            {"field_key": "competence", "normalized_value": "2026-09"},
            {"field_key": "amount", "normalized_value": "154.20"},
        ),
    )
    return blob, extraction


def _documents_database() -> PostgresDatabase:
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )
    env_file = os.environ.get("FINANCIAL_INTERPRETER_ENV_FILE", ".env.postgres-test")
    dsn = os.environ.get("DOCUMENTS_POSTGRES_TEST_DSN") or dotenv_values(env_file).get(
        "DOCUMENTS_POSTGRES_TEST_DSN"
    )
    if not dsn:
        pytest.skip("DOCUMENTS_POSTGRES_TEST_DSN is not configured")
    return PostgresDatabase(dsn)


def _remove_ingested_document(database, owner_id, document_id):
    with database.owner_transaction(owner_id) as connection:
        blob_row = connection.execute(
            """SELECT blob_id FROM docstore.documents
               WHERE owner_id=%s AND id=%s""",
            (owner_id, document_id),
        ).fetchone()
        if blob_row is None:
            return
        blob_id = blob_row[0]
        connection.execute(
            """DELETE FROM docstore.document_approvals
               WHERE owner_id=%s AND decision_id IN (
                   SELECT id FROM docstore.document_decisions
                   WHERE owner_id=%s AND document_id=%s
               )""",
            (owner_id, owner_id, document_id),
        )
        connection.execute(
            """DELETE FROM docstore.document_decisions
               WHERE owner_id=%s AND document_id=%s""",
            (owner_id, document_id),
        )
        for table in (
            "document_sources",
            "document_extractions",
            "audit_events",
            "document_revisions",
        ):
            entity_filter = (
                "entity_id=%s" if table == "audit_events" else "document_id=%s"
            )
            connection.execute(
                f"DELETE FROM docstore.{table} WHERE owner_id=%s AND {entity_filter}",
                (owner_id, document_id),
            )
        connection.execute(
            "DELETE FROM docstore.documents WHERE owner_id=%s AND id=%s",
            (owner_id, document_id),
        )
        connection.execute(
            "DELETE FROM docstore.document_blobs WHERE owner_id=%s AND id=%s",
            (owner_id, blob_id),
        )


def _remove_document_groups(database, owner_id, document_ids):
    with database.owner_transaction(owner_id) as connection:
        rows = connection.execute(
            """SELECT DISTINCT group_id FROM docstore.document_group_members
               WHERE owner_id=%s AND document_id=ANY(%s)""",
            (owner_id, list(document_ids)),
        ).fetchall()
        group_ids = [row[0] for row in rows]
        if not group_ids:
            return
        connection.execute(
            """DELETE FROM docstore.audit_events
               WHERE owner_id=%s AND entity_type='document_group'
                 AND entity_id=ANY(%s)""",
            (owner_id, group_ids),
        )
        connection.execute(
            """DELETE FROM docstore.document_group_members
               WHERE owner_id=%s AND group_id=ANY(%s)""",
            (owner_id, group_ids),
        )
        connection.execute(
            """DELETE FROM docstore.document_groups
               WHERE owner_id=%s AND id=ANY(%s)""",
            (owner_id, group_ids),
        )


def _seed_document(
    database,
    owner_id,
    document_id,
    target_id,
    *,
    confirmed,
    target_name=None,
    category=None,
    target_kind=None,
    document_type=None,
    period=None,
    insert_target=True,
):
    from uuid import UUID

    from psycopg.types.json import Jsonb

    owner_id = UUID(str(owner_id))
    blob_id = f"fi-document-blob-{uuid4().hex}"
    source_id = f"fi-document-source-{uuid4().hex}"
    extraction_id = f"fi-document-extraction-{uuid4().hex}"
    decision_id = f"fi-document-decision-{uuid4().hex}"
    approval_id = f"fi-document-approval-{uuid4().hex}"
    category = category or ("Contas" if not confirmed else "Notas fiscais")
    target_kind = target_kind or ("account" if category == "Contas" else "subject")
    target_name = target_name or (
        "Energia sintética" if not confirmed else "Fornecedor sintético"
    )
    period = period or ("2026-09" if not confirmed else "2026-08")
    values = {
        "category": category,
        "document_type": document_type or ("bill" if not confirmed else "nfe"),
        "target_id": target_id,
        "target_name": target_name,
        "competence": period if category == "Contas" else "",
        "organization_period": "" if category == "Contas" else period,
        "amount": "154.20",
        "confirmed": confirmed,
    }
    sha256 = uuid4().hex * 2
    now = "2026-10-08T12:00:00+00:00"

    with database.owner_transaction(owner_id) as connection:
        connection.execute(
            """INSERT INTO docstore.document_blobs
               (owner_id,id,sha256,size_bytes,detected_mime,storage_key,created_at)
               VALUES (%s,%s,%s,123,'application/pdf',%s,%s)""",
            (owner_id, blob_id, sha256, f"synthetic/{blob_id}", now),
        )
        if insert_target:
            connection.execute(
                """INSERT INTO docstore.document_targets
                   (owner_id,id,target_kind,name,category,created_at,updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (owner_id, target_id, target_kind, target_name, category, now, now),
            )
        connection.execute(
            """INSERT INTO docstore.documents
               (owner_id,id,blob_id,primary_original_name,current_revision,
                ingest_state,extraction_state,created_at,updated_at)
               VALUES (%s,%s,%s,%s,1,'stored','succeeded',%s,%s)""",
            (owner_id, document_id, blob_id, "conta-sintetica.pdf", now, now),
        )
        connection.execute(
            """INSERT INTO docstore.document_revisions
               (owner_id,document_id,revision,values_json,field_origins_json,
                actor,reason,created_at)
               VALUES (%s,%s,1,%s,%s,'test','fixture sintética',%s)""",
            (
                owner_id,
                document_id,
                Jsonb(values),
                Jsonb({"amount": {"source": "synthetic"}}),
                now,
            ),
        )
        connection.execute(
            """INSERT INTO docstore.document_sources
               (owner_id,id,document_id,source_kind,external_key,original_name,received_at)
               VALUES (%s,%s,%s,'local_upload',%s,%s,%s)""",
            (owner_id, source_id, document_id, source_id, "conta-sintetica.pdf", now),
        )
        connection.execute(
            """INSERT INTO docstore.document_extractions
               (owner_id,id,document_id,extractor_id,extractor_version,input_sha256,
                status,output_json,started_at,finished_at)
               VALUES (%s,%s,%s,'synthetic-reader','1',%s,'succeeded',%s,%s,%s)""",
            (
                owner_id,
                extraction_id,
                document_id,
                sha256,
                Jsonb(
                    {"fields": [{"field_key": "amount", "normalized_value": "154.20"}]}
                ),
                now,
                now,
            ),
        )
        connection.execute(
            """INSERT INTO docstore.document_decisions
               (owner_id,id,document_id,document_revision,decision_kind,result_json,
                ruleset_hash,extraction_ids_json,created_at)
               VALUES (%s,%s,%s,1,'classification',%s,%s,%s,%s)""",
            (
                owner_id,
                decision_id,
                document_id,
                Jsonb({"values": values}),
                "0" * 64,
                Jsonb([extraction_id]),
                now,
            ),
        )
        connection.execute(
            """INSERT INTO docstore.document_approvals
               (owner_id,id,decision_id,approval_kind,approved_at,actor)
               VALUES (%s,%s,%s,'human',%s,'synthetic-test')""",
            (owner_id, approval_id, decision_id, now),
        )
    return {
        "blob_id": blob_id,
        "source_id": source_id,
        "extraction_id": extraction_id,
        "decision_id": decision_id,
        "approval_id": approval_id,
        "sha256": sha256,
    }


def _remove_document(database, owner_id, document_id, target_id, record):
    with database.owner_transaction(owner_id) as connection:
        connection.execute(
            """DELETE FROM docstore.document_approvals
               WHERE owner_id=%s AND decision_id IN (
                   SELECT id FROM docstore.document_decisions
                   WHERE owner_id=%s AND document_id=%s
               )""",
            (owner_id, owner_id, document_id),
        )
        connection.execute(
            "DELETE FROM docstore.document_decisions WHERE owner_id=%s AND document_id=%s",
            (owner_id, document_id),
        )
        connection.execute(
            """DELETE FROM docstore.audit_events
               WHERE owner_id=%s AND entity_type='document' AND entity_id=%s""",
            (owner_id, document_id),
        )
    for table, column, value in (
        ("document_approvals", "id", record["approval_id"]),
        ("document_decisions", "id", record["decision_id"]),
        ("document_extractions", "id", record["extraction_id"]),
        ("document_sources", "id", record["source_id"]),
        ("document_revisions", "document_id", document_id),
        ("documents", "id", document_id),
        ("document_blobs", "id", record["blob_id"]),
        ("document_targets", "id", target_id),
    ):
        with database.owner_transaction(owner_id) as connection:
            connection.execute(
                f"DELETE FROM docstore.{table} WHERE owner_id=%s AND {column}=%s",
                (owner_id, value),
            )
