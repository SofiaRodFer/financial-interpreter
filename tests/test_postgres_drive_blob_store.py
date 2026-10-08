from __future__ import annotations

import io
from contextlib import contextmanager
from uuid import uuid4

import pytest

from financial_interpreter.infrastructure.file_store import BlobStoreError
from financial_interpreter.infrastructure.postgres.drive_blob_store import (
    PostgresDriveBlobStoreFactory,
)
from financial_interpreter.modules.authentication import AuthenticatedPrincipal


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def execute(self, sql, parameters):
        self.executed.append((sql, parameters))
        return _Result(self.rows)


class _Database:
    def __init__(self, rows):
        self.connection = _Connection(rows)
        self.owners = []

    @contextmanager
    def owner_transaction(self, owner_id):
        self.owners.append(owner_id)
        yield self.connection


class _Secrets:
    def __init__(self, token="synthetic-oauth-token-json"):
        self.token = token
        self.secret_ids = []

    def get(self, secret_ocid):
        self.secret_ids.append(secret_ocid)
        return self.token


class _Clients:
    def __init__(self, resource="synthetic-drive-resource"):
        self.resource = resource
        self.calls = []

    def create(self, token_json, *, expected_email, expected_subject_id):
        self.calls.append((token_json, expected_email, expected_subject_id))
        return self.resource


class _BlobStore:
    def __init__(self, root_folder_id):
        self.root_folder_id = root_folder_id
        self.put_calls = []
        self.open_calls = []

    def put(self, source):
        self.put_calls.append(source.read())
        return _BlobReference()

    def open_verified(self, storage_key, expected_sha256, expected_size):
        self.open_calls.append((storage_key, expected_sha256, expected_size))
        return io.BytesIO(b"verified")


class _BlobReference:
    sha256 = "a" * 64
    size_bytes = 1
    detected_mime = "application/pdf"
    storage_key = "gdrive:synthetic-file-id"


def _configured_row(root="drive-intake-123"):
    return (
        "synthetic@example.invalid",
        "synthetic-google-subject",
        "ocid1.vaultsecret.portfolio-example-c23400c6",
        root,
    )


def test_factory_lazily_resolves_only_one_owner_connection_and_caches_per_request():
    owner_id = uuid4()
    database = _Database([_configured_row()])
    secrets = _Secrets()
    clients = _Clients()
    stores = []

    def build_store(drive_resource, root_folder_id):
        assert drive_resource == "synthetic-drive-resource"
        store = _BlobStore(root_folder_id)
        stores.append(store)
        return store

    factory = PostgresDriveBlobStoreFactory(
        database, secrets, clients=clients, blob_store_builder=build_store
    )
    blobs = factory.for_principal(AuthenticatedPrincipal(owner_id))

    assert database.owners == []
    assert secrets.secret_ids == []
    assert clients.calls == []

    reference = blobs.put(io.BytesIO(b"synthetic document"))
    reopened = blobs.open_verified(reference.storage_key, reference.sha256, 1)
    with reopened:
        assert reopened.read() == b"verified"

    assert database.owners == [owner_id]
    assert "owner_id=%s" in database.connection.executed[0][0]
    assert database.connection.executed[0][1] == (owner_id,)
    assert secrets.secret_ids == [_configured_row()[2]]
    assert clients.calls == [
        (
            "synthetic-oauth-token-json",
            "synthetic@example.invalid",
            "synthetic-google-subject",
        )
    ]
    assert len(stores) == 1
    assert stores[0].root_folder_id == "drive-intake-123"
    assert stores[0].put_calls == [b"synthetic document"]
    assert stores[0].open_calls == [(reference.storage_key, reference.sha256, 1)]


def test_factory_fails_closed_without_configured_intake_root_before_reading_vault():
    owner_id = uuid4()
    database = _Database([])
    secrets = _Secrets()
    clients = _Clients()
    factory = PostgresDriveBlobStoreFactory(database, secrets, clients=clients)

    with pytest.raises(BlobStoreError, match="Configure uma conexão Drive"):
        factory.for_principal(AuthenticatedPrincipal(owner_id)).put(io.BytesIO(b"x"))

    assert database.owners == [owner_id]
    assert secrets.secret_ids == []
    assert clients.calls == []


def test_factory_refuses_ambiguous_active_intake_roots():
    owner_id = uuid4()
    database = _Database(
        [_configured_row("first-root"), _configured_row("second-root")]
    )
    secrets = _Secrets()
    clients = _Clients()
    factory = PostgresDriveBlobStoreFactory(database, secrets, clients=clients)

    with pytest.raises(BlobStoreError, match="mais de uma pasta de entrada"):
        factory.for_principal(AuthenticatedPrincipal(owner_id)).put(io.BytesIO(b"x"))

    assert secrets.secret_ids == []
    assert clients.calls == []


def test_factory_sanitizes_vault_and_google_errors():
    owner_id = uuid4()
    database = _Database([_configured_row()])

    class BrokenSecrets:
        def get(self, _secret_ocid):
            raise RuntimeError("private token payload")

    factory = PostgresDriveBlobStoreFactory(database, BrokenSecrets())
    with pytest.raises(BlobStoreError, match="Não foi possível preparar") as error:
        factory.for_principal(AuthenticatedPrincipal(owner_id)).put(io.BytesIO(b"x"))
    assert "private token payload" not in str(error.value)
