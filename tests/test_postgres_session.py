from __future__ import annotations

import pytest

from financial_interpreter.infrastructure.postgres.session import PostgresDatabase

VALID_DSN = "postgresql://runtime:synthetic-secret@db.example.test:5432/app?sslmode=verify-full"


def test_connection_string_is_redacted_from_repr():
    database = PostgresDatabase(VALID_DSN)

    assert "synthetic-secret" not in repr(database)
    assert "<redacted>" in repr(database)


@pytest.mark.parametrize(
    "connection_string",
    [
        "postgresql://runtime:secret@db.example.test:5432/app",
        "postgresql://runtime:secret@db.example.test:5432/app?sslmode=require",
        "postgresql://runtime:secret@db.example.test:5432/app?sslmode=disable",
    ],
)
def test_connection_requires_full_tls_verification(connection_string: str):
    with pytest.raises(ValueError, match="sslmode=verify-full"):
        PostgresDatabase(connection_string)


@pytest.mark.parametrize(
    "connection_string",
    [
        "postgresql://runtime@db.example.test:5432/app?sslmode=verify-full",
        "postgresql://runtime:@db.example.test:5432/app?sslmode=verify-full",
    ],
)
def test_connection_string_requires_username_and_password(connection_string: str):
    with pytest.raises(ValueError, match="Invalid PostgreSQL connection string"):
        PostgresDatabase(connection_string)


def test_invalid_owner_is_rejected_before_connecting():
    database = PostgresDatabase(VALID_DSN)

    with pytest.raises(ValueError, match="valid UUID"), database.owner_transaction(
        "not-a-uuid"
    ):
        pytest.fail("An invalid owner must be rejected before opening a connection")
