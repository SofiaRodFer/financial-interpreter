from __future__ import annotations

import os
from pathlib import Path

import pytest
from dotenv import dotenv_values

from financial_interpreter.infrastructure.postgres.session import PostgresDatabase

pytestmark = pytest.mark.integration


def test_hosted_drive_secret_reference_schema_is_owner_scoped_and_read_only():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL checks"
        )
    env_file = Path(
        os.environ.get("FINANCIAL_INTERPRETER_ENV_FILE", ".env.postgres-test")
    )
    dsn = os.environ.get("DOCUMENTS_POSTGRES_TEST_DSN")
    if not dsn and env_file.is_file():
        dsn = dotenv_values(env_file).get("DOCUMENTS_POSTGRES_TEST_DSN")
    if not dsn:
        pytest.skip("DOCUMENTS_POSTGRES_TEST_DSN is not configured")

    owner = "f8908c62-09b3-489d-b70b-a8d3345b8ba1"
    database = PostgresDatabase(dsn)
    with database.owner_transaction(owner) as connection:
        row = connection.execute(
            """SELECT c.relrowsecurity,c.relforcerowsecurity,
                      has_table_privilege(current_user,
                          'docstore.google_drive_connections','SELECT'),
                      has_table_privilege(current_user,
                          'docstore.google_drive_connections','INSERT'),
                      has_table_privilege(current_user,
                          'docstore.google_drive_connections','UPDATE'),
                      has_table_privilege(current_user,
                          'docstore.google_drive_connections','DELETE'),
                      EXISTS (SELECT 1 FROM pg_catalog.pg_constraint fk
                              WHERE fk.conname='document_target_destinations_drive_connection_fk'
                                AND fk.conrelid='docstore.document_target_destinations'::regclass),
                      EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
                              WHERE a.attrelid='docstore.google_drive_connections'::regclass
                                AND a.attname='intake_root_folder_id'
                                AND a.atttypid='text'::regtype AND NOT a.attnotnull),
                      EXISTS (SELECT 1 FROM pg_catalog.pg_constraint ck
                              WHERE ck.conname='google_drive_connections_intake_root_folder_id_check'
                                AND ck.conrelid='docstore.google_drive_connections'::regclass
                                AND ck.convalidated)
               FROM pg_catalog.pg_class c
               WHERE c.oid='docstore.google_drive_connections'::regclass"""
        ).fetchone()

    assert row == (True, True, True, False, False, False, True, True, True)
