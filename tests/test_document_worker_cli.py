from __future__ import annotations

import signal
import sys
from uuid import uuid4

import pytest

from financial_interpreter import cli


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
        def __init__(self, dsn):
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
    assert captured["owner_id"] == owner_id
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
