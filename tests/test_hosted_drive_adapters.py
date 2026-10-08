from __future__ import annotations

import base64
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from financial_interpreter.connectors.google_drive import GOOGLE_DRIVE_FULL_SCOPE
from financial_interpreter.connectors.google_drive_hosted import (
    GoogleDriveHostedAuthorizationError,
    GoogleDriveHostedClientFactory,
)
from financial_interpreter.infrastructure.oci_vault import (
    OciVaultSecretReader,
    VaultSecretReadError,
)
from financial_interpreter.infrastructure.postgres.drive_move_connections import (
    PostgresDriveMoveConnectionProvider,
)
from financial_interpreter.modules.documents.drive_move_service import (
    DriveMovePlanningError,
)

_SECRET_OCID = "ocid1.vaultsecret.oc1.sa-saopaulo-1.syntheticsecret123"


class _VaultClient:
    def __init__(self, content: str, content_type: str = "BASE64") -> None:
        self.content = content
        self.content_type = content_type
        self.calls: list[str] = []

    def get_secret_bundle(self, *, secret_id: str):
        self.calls.append(secret_id)
        return SimpleNamespace(
            data=SimpleNamespace(
                secret_bundle_content=SimpleNamespace(
                    content_type=self.content_type, content=self.content
                )
            )
        )


def test_oci_vault_reader_decodes_base64_without_recreating_the_client():
    expected = '{"refresh_token":"synthetic"}'
    client = _VaultClient(base64.b64encode(expected.encode()).decode())
    reader = OciVaultSecretReader(lambda: client)

    assert reader.get(_SECRET_OCID) == expected
    assert reader.get(_SECRET_OCID) == expected
    assert client.calls == [_SECRET_OCID, _SECRET_OCID]


def test_oci_vault_reader_rejects_bad_references_and_redacts_provider_errors():
    reader = OciVaultSecretReader(lambda: _VaultClient("not-base64!"))
    with pytest.raises(VaultSecretReadError):
        reader.get("not-an-ocid")
    with pytest.raises(VaultSecretReadError) as error:
        reader.get(_SECRET_OCID)
    assert "not-base64" not in str(error.value)

    class _FailingClient:
        def get_secret_bundle(self, **_kwargs):
            raise RuntimeError("sensitive provider response")

    with pytest.raises(VaultSecretReadError) as provider_error:
        OciVaultSecretReader(lambda: _FailingClient()).get(_SECRET_OCID)
    assert "sensitive provider response" not in str(provider_error.value)


class _Credentials:
    def __init__(self, *, expired: bool = False, scope_ok: bool = True) -> None:
        self.refresh_token = "synthetic-refresh-token"
        self.expired = expired
        self.valid = not expired
        self.scope_ok = scope_ok
        self.refresh_calls = 0

    def has_scopes(self, scopes):
        return scopes == [GOOGLE_DRIVE_FULL_SCOPE] and self.scope_ok

    def refresh(self, _request):
        self.refresh_calls += 1
        self.expired = False
        self.valid = True


class _IdentityClient:
    def __init__(self, identity):
        self.identity = identity

    def account_identity(self):
        return self.identity


def _google_factory(credentials: _Credentials, identity: dict[str, str]):
    requested = []
    drive_resource = object()
    factory = GoogleDriveHostedClientFactory(
        credentials_factory=lambda token: requested.append(token) or credentials,
        request_factory=lambda: "synthetic-auth-request",
        drive_builder=lambda *args, **kwargs: drive_resource,
        identity_client_factory=lambda _drive: _IdentityClient(identity),
    )
    return factory, requested, drive_resource


def test_google_hosted_factory_refreshes_and_checks_both_account_identifiers():
    credentials = _Credentials(expired=True)
    factory, requested, drive_resource = _google_factory(
        credentials,
        {"email": "DRIVE-TEST@example.com", "subject_id": "subject-7"},
    )

    actual = factory.create(
        '{"refresh_token":"synthetic","scopes":["https://www.googleapis.com/auth/drive"]}',
        expected_email="drive-test@example.com",
        expected_subject_id="subject-7",
    )

    assert actual is drive_resource
    assert credentials.refresh_calls == 1
    assert requested[0]["scopes"] == [GOOGLE_DRIVE_FULL_SCOPE]


def test_google_hosted_factory_rejects_wrong_account_and_missing_refresh_grant():
    factory, _, _ = _google_factory(
        _Credentials(), {"email": "other@example.com", "subject_id": "subject-7"}
    )
    with pytest.raises(GoogleDriveHostedAuthorizationError, match="outra conta"):
        factory.create(
            '{"refresh_token":"synthetic","scopes":["https://www.googleapis.com/auth/drive"]}',
            expected_email="drive-test@example.com",
            expected_subject_id="subject-7",
        )

    no_refresh = _Credentials()
    no_refresh.refresh_token = None
    factory, _, _ = _google_factory(
        no_refresh,
        {"email": "drive-test@example.com", "subject_id": "subject-7"},
    )
    with pytest.raises(GoogleDriveHostedAuthorizationError, match="escopo"):
        factory.create(
            '{"refresh_token":"synthetic","scopes":["https://www.googleapis.com/auth/drive"]}',
            expected_email="drive-test@example.com",
            expected_subject_id="subject-7",
        )


def test_google_hosted_factory_does_not_infer_scope_missing_from_stored_grant():
    factory, requested, _ = _google_factory(
        _Credentials(), {"email": "drive-test@example.com", "subject_id": "subject-7"}
    )

    with pytest.raises(GoogleDriveHostedAuthorizationError, match="escopo"):
        factory.create(
            '{"refresh_token":"synthetic","scopes":["drive.metadata.readonly"]}',
            expected_email="drive-test@example.com",
            expected_subject_id="subject-7",
        )

    assert requested == []


class _Cursor:
    def __init__(self, row):
        self.row = row
        self.query = ""
        self.params = ()

    def execute(self, query, params):
        self.query = query
        self.params = params
        return self

    def fetchone(self):
        return self.row


class _Connection:
    def __init__(self, row):
        self.cursor = _Cursor(row)

    def execute(self, query, params):
        return self.cursor.execute(query, params)


class _Database:
    def __init__(self, row):
        self.row = row
        self.owner = None
        self.connection = _Connection(row)

    @contextmanager
    def owner_transaction(self, owner_id):
        self.owner = owner_id
        yield self.connection


class _Secrets:
    def __init__(self, token="synthetic-token"):
        self.token = token
        self.requested = []

    def get(self, secret_ocid):
        self.requested.append(secret_ocid)
        return self.token


class _Clients:
    def __init__(self):
        self.calls = []
        self.resource = object()

    def create(self, token_json, *, expected_email, expected_subject_id):
        self.calls.append((token_json, expected_email, expected_subject_id))
        return self.resource


def test_postgres_connection_provider_resolves_only_the_owner_target_configuration():
    owner_id = uuid4()
    database = _Database(
        (
            "drive-connection-1",
            "test@example.com",
            "google-subject-1",
            _SECRET_OCID,
            "test-root-1",
            "target-1",
            "Contas",
            "Energia",
            "YYYY/MM",
        )
    )
    secrets, clients = _Secrets(), _Clients()
    provider = PostgresDriveMoveConnectionProvider(database, secrets, clients)

    result = provider.resolve(owner_id, "target-1")

    assert database.owner == owner_id
    assert database.connection.cursor.params == (owner_id, "target-1")
    assert "c.status='active'" in database.connection.cursor.query
    assert "d.is_current" in database.connection.cursor.query
    assert secrets.requested == [_SECRET_OCID]
    assert clients.calls == [
        ("synthetic-token", "test@example.com", "google-subject-1")
    ]
    assert result.connection_id == "drive-connection-1"
    assert result.root_folder_id == "test-root-1"
    assert result.target_id == "target-1"
    assert result.category == "Contas"
    assert result.folder_label == "Energia"
    assert result.period_layout == "YYYY/MM"
    assert result.drive_resource is clients.resource


def test_postgres_connection_provider_fails_closed_for_unconfigured_target():
    owner_id = uuid4()
    database = _Database(None)
    secrets, clients = _Secrets(), _Clients()
    provider = PostgresDriveMoveConnectionProvider(database, secrets, clients)

    with pytest.raises(DriveMovePlanningError, match="não tem uma conexão"):
        provider.resolve(owner_id, "unconfigured-target")

    assert secrets.requested == []
    assert clients.calls == []
