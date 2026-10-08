from __future__ import annotations

import psycopg
import pytest

from financial_interpreter.infrastructure.postgres.session import (
    PostgresConnectionError,
    PostgresDatabase,
)

VALID_DSN = (
    "postgresql://runtime:synthetic-secret@db.example.test:5432/app?sslmode=verify-full"
)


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

    with (
        pytest.raises(ValueError, match="valid UUID"),
        database.owner_transaction("not-a-uuid"),
    ):
        pytest.fail("An invalid owner must be rejected before opening a connection")


def test_connection_errors_do_not_expose_connection_details(monkeypatch):
    database = PostgresDatabase(VALID_DSN)
    monkeypatch.setattr(
        psycopg,
        "connect",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            psycopg.OperationalError("synthetic-secret provider error")
        ),
    )

    with pytest.raises(PostgresConnectionError) as error:
        with database.owner_transaction("a0a1a2a3-a4a5-46a7-88a9-000000000001"):
            pytest.fail("A mocked connection failure must be raised before the scope")

    assert "synthetic-secret" not in str(error.value)


def test_deployment_ca_overrides_dsn_path_without_weakening_tls(tmp_path, monkeypatch):
    certificate = tmp_path / "ca.crt"
    certificate.write_text("synthetic-public-ca")
    database = PostgresDatabase(
        VALID_DSN + "&sslrootcert=/old/mac/path", sslrootcert=str(certificate)
    )

    def connect(dsn, **kwargs):
        assert "sslmode=verify-full" in dsn
        assert kwargs["sslrootcert"] == str(certificate)
        raise psycopg.OperationalError("synthetic")

    monkeypatch.setattr(psycopg, "connect", connect)
    with (
        pytest.raises(PostgresConnectionError),
        database.owner_transaction("a0a1a2a3-a4a5-46a7-88a9-000000000001"),
    ):
        pass


def test_missing_deployment_ca_fails_before_connection(tmp_path):
    with pytest.raises(ValueError, match="certificado"):
        PostgresDatabase(VALID_DSN, sslrootcert=str(tmp_path / "missing.crt"))
