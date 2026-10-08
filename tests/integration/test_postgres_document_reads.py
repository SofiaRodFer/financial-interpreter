from __future__ import annotations

import os
from uuid import uuid4

import pytest
from dotenv import dotenv_values

from financial_interpreter.infrastructure.postgres.document_reads import (
    PostgresDocumentReadRepository,
)
from financial_interpreter.infrastructure.postgres.session import PostgresDatabase

pytestmark = pytest.mark.integration


def test_document_read_repository_returns_only_owner_scoped_metadata():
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

    database = PostgresDatabase(dsn)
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


def _seed_document(database, owner_id, document_id, target_id, *, confirmed):
    from uuid import UUID

    from psycopg.types.json import Jsonb

    owner_id = UUID(str(owner_id))
    blob_id = f"fi-document-blob-{uuid4().hex}"
    source_id = f"fi-document-source-{uuid4().hex}"
    extraction_id = f"fi-document-extraction-{uuid4().hex}"
    decision_id = f"fi-document-decision-{uuid4().hex}"
    approval_id = f"fi-document-approval-{uuid4().hex}"
    category = "Contas" if not confirmed else "Notas fiscais"
    target_kind = "account" if not confirmed else "subject"
    target_name = "Energia sintética" if not confirmed else "Fornecedor sintético"
    period = "2026-09" if not confirmed else "2026-08"
    values = {
        "category": category,
        "document_type": "bill" if not confirmed else "nfe",
        "target_id": target_id,
        "target_name": target_name,
        "competence": period if not confirmed else "",
        "organization_period": "" if not confirmed else period,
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
