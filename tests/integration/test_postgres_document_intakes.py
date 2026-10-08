from __future__ import annotations

import hashlib
import io
import os
from uuid import uuid4

import pytest
from dotenv import dotenv_values

from financial_interpreter.infrastructure.oci_object_storage import OciStagedBlob
from financial_interpreter.infrastructure.postgres.document_intake_service_factory import (
    PostgresDocumentIntakeServiceFactory,
)
from financial_interpreter.infrastructure.postgres.document_intakes import (
    DocumentIntakeConflict,
    PostgresDocumentIntakeStore,
)
from financial_interpreter.infrastructure.postgres.job_store import PostgresJobStore
from financial_interpreter.infrastructure.postgres.session import PostgresDatabase
from financial_interpreter.modules.authentication import AuthenticatedPrincipal

pytestmark = pytest.mark.integration


def test_reservation_staging_metadata_and_ingest_job_are_owner_scoped_and_idempotent():
    database = _documents_database()
    owner_id, other_owner_id = uuid4(), uuid4()
    idempotency_key = f"synthetic:{uuid4()}"
    store = PostgresDocumentIntakeStore(database, owner_id)
    other_store = PostgresDocumentIntakeStore(database, other_owner_id)
    intake_id = None
    job_id = None
    job_key = None
    try:
        first, created = store.reserve(
            "local_upload", idempotency_key, "conta-sintetica.pdf"
        )
        intake_id = first.id
        repeated, repeated_created = store.reserve(
            "local_upload", idempotency_key, "conta-sintetica.pdf"
        )

        assert created is True
        assert repeated_created is False
        assert repeated.id == first.id
        assert first.status == "receiving"
        assert other_store.get(first.id) is None
        with pytest.raises(DocumentIntakeConflict, match="outro nome"):
            store.reserve("local_upload", idempotency_key, "outra-conta.pdf")

        blob = _staged_blob(first.id, b"%PDF-1.4\nsynthetic bill\n%%EOF\n")
        queued, job_created = store.stage_and_enqueue(first.id, blob)
        job_id = queued.job_id
        job_key = f"document-intake:{first.id}"
        repeated_queued, repeated_job_created = store.stage_and_enqueue(first.id, blob)

        assert queued.status == "queued"
        assert queued.storage_key == blob.storage_key
        assert queued.sha256 == blob.sha256
        assert queued.size_bytes == blob.size_bytes
        assert queued.detected_mime == blob.detected_mime
        assert job_created is True
        assert repeated_job_created is False
        assert repeated_queued.job_id == queued.job_id
        assert other_store.get(first.id) is None

        with database.owner_transaction(owner_id) as connection:
            job = connection.execute(
                """SELECT kind,payload_json,idempotency_key,status
                   FROM docstore.jobs WHERE owner_id=%s AND id=%s""",
                (owner_id, job_id),
            ).fetchone()
            assert job == (
                "ingest_remote",
                {"intake_id": first.id},
                job_key,
                "queued",
            )

        conflicting_blob = _staged_blob(
            first.id, b"%PDF-1.4\ndifferent synthetic bill\n%%EOF\n"
        )
        with pytest.raises(DocumentIntakeConflict, match="outro arquivo"):
            store.stage_and_enqueue(first.id, conflicting_blob)
        assert PostgresJobStore(database, owner_id).get(job_id) is not None
    finally:
        _cleanup(database, owner_id, intake_id, job_key)


def test_stage_and_job_reject_out_of_range_blob_metadata_without_mutation():
    database = _documents_database()
    owner_id = uuid4()
    idempotency_key = f"synthetic:{uuid4()}"
    store = PostgresDocumentIntakeStore(database, owner_id)
    intake_id = None
    job_key = None
    try:
        receipt, _created = store.reserve(
            "telegram", idempotency_key, "telegram-sintetico.pdf"
        )
        intake_id = receipt.id
        job_key = f"document-intake:{receipt.id}"
        impossible_size = _staged_blob(
            receipt.id, b"%PDF-1.4\nsynthetic bill\n%%EOF\n", size_bytes=2**63
        )

        with pytest.raises(OverflowError):
            store.stage_and_enqueue(receipt.id, impossible_size)

        pending = store.get(receipt.id)
        assert pending is not None
        assert pending.status == "receiving"
        assert pending.storage_key is None
        assert pending.job_id is None
        with database.owner_transaction(owner_id) as connection:
            assert (
                connection.execute(
                    """SELECT count(*) FROM docstore.jobs
                       WHERE owner_id=%s AND idempotency_key=%s""",
                    (owner_id, job_key),
                ).fetchone()[0]
                == 0
            )
    finally:
        _cleanup(database, owner_id, intake_id, job_key)


def test_request_scoped_intake_service_enqueues_one_synthetic_upload_per_key():
    database = _documents_database()
    owner_id = uuid4()
    idempotency_key = f"synthetic-api:{uuid4()}"
    original = b"%PDF-1.4\nSynthetic document intake\n%%EOF\n"

    class Staging:
        max_bytes = 20_000_000

        def __init__(self):
            self.calls = 0

        def put_for_intake(self, source, *, intake_id):
            self.calls += 1
            content = source.read()
            return OciStagedBlob(
                sha256=hashlib.sha256(content).hexdigest(),
                size_bytes=len(content),
                detected_mime="application/pdf",
                storage_key=f"oci-stage:synthetic/{intake_id}.bin",
                created=True,
            )

    staging = Staging()
    service = PostgresDocumentIntakeServiceFactory(
        database, staging
    ).document_intake_service(AuthenticatedPrincipal(owner_id))
    intake_id = None
    job_key = None
    try:
        first = service.receive(
            io.BytesIO(original),
            "synthetic-bill.pdf",
            source_kind="local_upload",
            idempotency_key=idempotency_key,
        )
        intake_id = first["id"]
        job_key = f"document-intake:{intake_id}"
        repeated = service.receive(
            io.BytesIO(original),
            "synthetic-bill.pdf",
            source_kind="local_upload",
            idempotency_key=idempotency_key,
        )

        assert first["status"] == "queued"
        assert first["deduplicated"] is False
        assert repeated["id"] == intake_id
        assert repeated["deduplicated"] is True
        assert service.get(intake_id)["status"] == "queued"
        assert staging.calls == 1
        assert PostgresJobStore(database, owner_id).get(first["job_id"]) is not None
        with database.owner_transaction(owner_id) as connection:
            assert (
                connection.execute(
                    """SELECT count(*) FROM docstore.jobs
                       WHERE owner_id=%s AND idempotency_key=%s""",
                    (owner_id, job_key),
                ).fetchone()[0]
                == 1
            )
    finally:
        _cleanup(database, owner_id, intake_id, job_key)


def _staged_blob(intake_id, content, *, size_bytes=None):
    return OciStagedBlob(
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content) if size_bytes is None else size_bytes,
        detected_mime="application/pdf",
        storage_key=f"oci-stage:document-staging/{intake_id}.bin",
        created=True,
    )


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


def _cleanup(database, owner_id, intake_id, job_key):
    if intake_id is None:
        return
    with database.owner_transaction(owner_id) as connection:
        connection.execute(
            """DELETE FROM docstore.document_intake_receipts
               WHERE owner_id=%s AND id=%s""",
            (owner_id, intake_id),
        )
        if job_key is not None:
            connection.execute(
                """DELETE FROM docstore.jobs
                   WHERE owner_id=%s AND idempotency_key=%s""",
                (owner_id, job_key),
            )
