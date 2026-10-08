from __future__ import annotations

import signal
import sys
from uuid import uuid4

import pytest

from financial_interpreter.entrypoints import cli


def test_hosted_worker_cli_reads_database_secret_and_starts_owner_scoped_worker(
    monkeypatch,
):
    owner_id = str(uuid4())
    captured = {}
    active_handlers = {}
    restored_handlers = {}

    def replace_signal_handler(signum, handler):
        previous = active_handlers.get(signum, "previous-handler")
        active_handlers[signum] = handler
        if handler == "previous-handler":
            restored_handlers[signum] = handler
        return previous

    class Secrets:
        def get(self, secret_ocid):
            captured["secret_ocid"] = secret_ocid
            return "synthetic-postgres-dsn"

    class Database:
        def __init__(self, dsn, *, sslrootcert=None):
            captured["dsn"] = dsn

    class Connections:
        def __init__(self, database, secrets):
            captured["connection_dependencies"] = (database, secrets)

    class Worker:
        def run_forever(self):
            captured["started"] = True
            active_handlers[signal.SIGTERM](signal.SIGTERM, None)

        def stop(self):
            captured["stop_requested"] = True

    class WorkerFactory:
        def __init__(self, database, connections):
            captured["worker_dependencies"] = (database, connections)

        def create(self, resolved_owner_id, worker_id):
            captured["owner_id"] = resolved_owner_id
            captured["worker_id"] = worker_id
            return Worker()

    monkeypatch.setattr(cli, "OciVaultSecretReader", Secrets)
    monkeypatch.setattr(cli, "PostgresDatabase", Database)
    monkeypatch.setattr(cli, "PostgresDriveMoveConnectionProvider", Connections)
    monkeypatch.setattr(cli, "PostgresDriveMoveWorkerFactory", WorkerFactory)
    monkeypatch.setattr(cli.signal, "signal", replace_signal_handler)
    monkeypatch.setattr(sys, "argv", ["financial-interpreter", "run-drive-worker"])
    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")
    monkeypatch.setenv(
        "DOCUMENTS_DATABASE_SECRET_OCID",
        "ocid1.vaultsecret.oc1.sa-saopaulo-1.syntheticsecret",
    )
    monkeypatch.setenv("DOCUMENT_WORKER_OWNER_ID", owner_id)
    monkeypatch.setenv("DOCUMENT_WORKER_ID", "synthetic-worker")

    cli.main()

    assert captured["secret_ocid"].startswith("ocid1.vaultsecret.")
    assert captured["dsn"] == "synthetic-postgres-dsn"
    assert str(captured["owner_id"]) == owner_id
    assert captured["worker_id"] == "synthetic-worker"
    assert captured["started"] is True
    assert captured["stop_requested"] is True
    assert set(restored_handlers) == {signal.SIGTERM, signal.SIGINT}


def test_hosted_worker_cli_fails_closed_before_vault_access_without_hosted_mode(
    monkeypatch,
):
    monkeypatch.setattr(
        cli,
        "OciVaultSecretReader",
        lambda: pytest.fail("Vault não deve ser consultada fora do modo hosted"),
    )
    monkeypatch.setattr(sys, "argv", ["financial-interpreter", "run-drive-worker"])
    monkeypatch.delenv("APP_RUNTIME_MODE", raising=False)
    monkeypatch.setenv(
        "DOCUMENTS_DATABASE_SECRET_OCID",
        "ocid1.vaultsecret.oc1.sa-saopaulo-1.syntheticsecret",
    )
    monkeypatch.setenv("DOCUMENT_WORKER_OWNER_ID", str(uuid4()))

    with pytest.raises(SystemExit, match="2"):
        cli.main()


def test_document_intake_worker_uses_environment_selected_hosted_resources(
    monkeypatch,
):
    owner_id = str(uuid4())
    captured = {}
    active_handlers = {}
    restored_handlers = {}

    def replace_signal_handler(signum, handler):
        previous = active_handlers.get(signum, "previous-handler")
        active_handlers[signum] = handler
        if handler == "previous-handler":
            restored_handlers[signum] = handler
        return previous

    class OCR:
        def assert_ready(self):
            captured["ocr_ready"] = True

    class Secrets:
        def get(self, secret_ocid):
            captured["secret_ocid"] = secret_ocid
            return "synthetic-postgres-dsn"

    class Database:
        def __init__(self, dsn, *, sslrootcert=None):
            captured["dsn"] = dsn

    class Staging:
        def __init__(self, namespace, bucket, *, prefix):
            captured["staging"] = (namespace, bucket, prefix)

    class BlobStores:
        def __init__(self, database, secrets):
            captured["blob_stores"] = (database, secrets)

    class DocumentServices:
        def __init__(self, database, blob_stores, *, extractor):
            captured["document_services"] = (database, blob_stores, extractor)

    class Worker:
        def run_forever(self):
            captured["started"] = True
            active_handlers[signal.SIGTERM](signal.SIGTERM, None)

        def stop(self):
            captured["stop_requested"] = True

    class WorkerFactory:
        def __init__(self, database, staging, document_services):
            captured["worker_dependencies"] = (database, staging, document_services)

        def create(self, resolved_owner_id, worker_id):
            captured["owner_id"] = resolved_owner_id
            captured["worker_id"] = worker_id
            return Worker()

    monkeypatch.setattr(cli, "TesseractOCR", OCR)
    monkeypatch.setattr(cli, "OciVaultSecretReader", Secrets)
    monkeypatch.setattr(cli, "PostgresDatabase", Database)
    monkeypatch.setattr(cli, "OciObjectStorageStagingStore", Staging)
    monkeypatch.setattr(cli, "PostgresDriveBlobStoreFactory", BlobStores)
    monkeypatch.setattr(cli, "PostgresDocumentServiceFactory", DocumentServices)
    monkeypatch.setattr(cli, "PostgresDocumentIntakeWorkerFactory", WorkerFactory)
    monkeypatch.setattr(cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(cli.signal, "signal", replace_signal_handler)
    monkeypatch.setattr(
        sys, "argv", ["financial-interpreter", "run-document-intake-worker"]
    )
    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")
    monkeypatch.setenv(
        "DOCUMENTS_DATABASE_SECRET_OCID",
        "ocid1.vaultsecret.oc1.sa-saopaulo-1.syntheticsecret",
    )
    monkeypatch.setenv("DOCUMENT_WORKER_OWNER_ID", owner_id)
    monkeypatch.setenv("DOCUMENT_STAGING_NAMESPACE", "synthetic-namespace")
    monkeypatch.setenv("DOCUMENT_STAGING_BUCKET", "synthetic-private-bucket")
    monkeypatch.setenv("DOCUMENT_STAGING_PREFIX", "incoming")
    monkeypatch.setenv("DOCUMENT_WORKER_ID", "synthetic-intake-worker")

    cli.main()

    assert captured["ocr_ready"] is True
    assert captured["secret_ocid"].startswith("ocid1.vaultsecret.")
    assert captured["dsn"] == "synthetic-postgres-dsn"
    assert captured["staging"] == (
        "synthetic-namespace",
        "synthetic-private-bucket",
        "incoming",
    )
    assert str(captured["owner_id"]) == owner_id
    assert captured["worker_id"] == "synthetic-intake-worker"
    assert captured["started"] is True
    assert captured["stop_requested"] is True
    assert set(restored_handlers) == {signal.SIGTERM, signal.SIGINT}


def test_document_intake_worker_fails_before_vault_when_local_ocr_is_missing(
    monkeypatch,
):
    class UnavailableOCR:
        def assert_ready(self):
            raise cli.OCRUnavailable("synthetic tool absence")

    monkeypatch.setattr(cli, "TesseractOCR", UnavailableOCR)
    monkeypatch.setattr(
        cli,
        "OciVaultSecretReader",
        lambda: pytest.fail("Vault não deve ser consultada sem OCR local pronto"),
    )
    monkeypatch.setattr(cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        sys, "argv", ["financial-interpreter", "run-document-intake-worker"]
    )
    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")
    monkeypatch.setenv(
        "DOCUMENTS_DATABASE_SECRET_OCID",
        "ocid1.vaultsecret.oc1.sa-saopaulo-1.syntheticsecret",
    )
    monkeypatch.setenv("DOCUMENT_WORKER_OWNER_ID", str(uuid4()))
    monkeypatch.setenv("DOCUMENT_STAGING_NAMESPACE", "synthetic-namespace")
    monkeypatch.setenv("DOCUMENT_STAGING_BUCKET", "synthetic-private-bucket")

    with pytest.raises(SystemExit, match="2"):
        cli.main()


def test_postgres_migration_cli_uses_local_domain_dsn_for_preview(monkeypatch, capsys):
    from financial_interpreter.infrastructure.postgres.migrations import (
        PostgresMigrationResult,
    )

    captured = {}

    class Migrator:
        def run(self, domain, dsn, *, apply):
            captured.update(domain=domain, dsn=dsn, apply=apply)
            return PostgresMigrationResult(domain, (), ("0001_synthetic.sql",), False)

    loaded_env_paths = []
    monkeypatch.setattr(
        cli, "load_dotenv", lambda path=None: loaded_env_paths.append(path)
    )
    monkeypatch.setattr(cli, "PostgresSchemaMigrator", Migrator)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "financial-interpreter",
            "migrate-postgres",
            "--domain",
            "documents",
            "--env-file",
            ".env.postgres-test",
        ],
    )
    monkeypatch.setenv("APP_RUNTIME_MODE", "local")
    monkeypatch.setenv(
        "FINANCIAL_DOCUMENT_MIGRATION_DSN",
        "postgresql://synthetic-secret-must-not-print",
    )

    cli.main()

    assert captured == {
        "domain": "documents",
        "dsn": "postgresql://synthetic-secret-must-not-print",
        "apply": False,
    }
    assert loaded_env_paths == [".env.postgres-test"]
    assert "synthetic-secret-must-not-print" not in capsys.readouterr().out


def test_postgres_migration_cli_explains_where_to_find_missing_local_dsn(
    monkeypatch, capsys
):
    monkeypatch.setattr(cli, "load_dotenv", lambda *_args: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "financial-interpreter",
            "migrate-postgres",
            "--domain",
            "documents",
            "--env-file",
            ".env.postgres-test",
        ],
    )
    monkeypatch.setenv("APP_RUNTIME_MODE", "local")
    monkeypatch.delenv("FINANCIAL_DOCUMENT_MIGRATION_DSN", raising=False)

    with pytest.raises(SystemExit, match="2"):
        cli.main()

    error = capsys.readouterr().err
    assert "Connect > Session pooler > URI" in error
    assert "[YOUR-PASSWORD]" in error
    assert "fi_app" in error


def test_postgres_migration_cli_reads_domain_secret_from_vault_when_hosted(
    monkeypatch, capsys
):
    from financial_interpreter.infrastructure.postgres.migrations import (
        PostgresMigrationResult,
    )

    captured = {}
    synthetic_dsn = "postgresql://synthetic-secret-must-not-print"
    secret_ocid = "ocid1.vaultsecret.oc1.sa-saopaulo-1.syntheticmigration"

    class Secrets:
        def get(self, ocid):
            captured["secret_ocid"] = ocid
            return synthetic_dsn

    class Migrator:
        def run(self, domain, dsn, *, apply):
            captured.update(domain=domain, dsn=dsn, apply=apply)
            return PostgresMigrationResult(domain, (1,), (), True)

    monkeypatch.setattr(
        cli,
        "load_dotenv",
        lambda *_args: pytest.fail("modo hosted não deve carregar arquivo dotenv"),
    )
    monkeypatch.setattr(cli, "OciVaultSecretReader", Secrets)
    monkeypatch.setattr(cli, "PostgresSchemaMigrator", Migrator)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "financial-interpreter",
            "migrate-postgres",
            "--domain",
            "finance",
            "--apply",
        ],
    )
    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")
    monkeypatch.setenv("FINANCIAL_FINANCE_MIGRATION_SECRET_OCID", secret_ocid)
    monkeypatch.delenv("FINANCIAL_FINANCE_MIGRATION_DSN", raising=False)

    cli.main()

    assert captured == {
        "secret_ocid": secret_ocid,
        "domain": "finance",
        "dsn": synthetic_dsn,
        "apply": True,
    }
    assert synthetic_dsn.removeprefix("postgresql://") not in capsys.readouterr().out
