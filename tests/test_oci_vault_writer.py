from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from financial_interpreter.infrastructure.oci_vault import (
    OciVaultSecretWriter,
    VaultSecretWriteError,
)

SECRET_OCID = "ocid1.vaultsecret.oc1.example123456789"


class _VaultClient:
    def __init__(self, *, lifecycle_state: str = "ACTIVE") -> None:
        self.lifecycle_state = lifecycle_state
        self.read_ids: list[str] = []
        self.updated: tuple[str, object, str] | None = None

    def get_secret(self, *, secret_id: str):
        self.read_ids.append(secret_id)
        return SimpleNamespace(
            data=SimpleNamespace(lifecycle_state=self.lifecycle_state),
            headers={"etag": "etag-1"},
        )

    def update_secret(self, *, secret_id: str, update_secret_details, if_match: str):
        self.updated = (secret_id, update_secret_details, if_match)


class _Models:
    class Base64SecretContentDetails:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)

    class UpdateSecretDetails:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)


def test_writer_creates_current_version_using_etag_and_base64_payload():
    client = _VaultClient()
    writer = OciVaultSecretWriter(lambda: client, lambda: _Models)
    secret_value = '{"refresh_token":"synthetic-value"}'

    writer.put(SECRET_OCID, secret_value)

    assert client.read_ids == [SECRET_OCID]
    assert client.updated is not None
    secret_id, details, etag = client.updated
    assert secret_id == SECRET_OCID
    assert etag == "etag-1"
    content = details.secret_content
    assert content.content_type == "BASE64"
    assert content.stage == "CURRENT"
    assert content.name.startswith("app-")
    assert base64.b64decode(content.content).decode() == secret_value


def test_writer_uses_real_oci_sdk_request_models_when_extra_is_installed():
    oci = pytest.importorskip("oci")
    client = _VaultClient()
    writer = OciVaultSecretWriter(lambda: client)

    writer.put(SECRET_OCID, '{"refresh_token":"synthetic-value"}')

    assert client.updated is not None
    _, details, _ = client.updated
    assert isinstance(details, oci.vault.models.UpdateSecretDetails)
    assert isinstance(
        details.secret_content, oci.vault.models.Base64SecretContentDetails
    )


@pytest.mark.parametrize(
    ("secret_ocid", "value"),
    [
        ("not-an-ocid", "synthetic-value"),
        (SECRET_OCID, ""),
        (SECRET_OCID, "x" * (25 * 1024 + 1)),
    ],
)
def test_writer_rejects_invalid_reference_or_content_before_remote_call(
    secret_ocid: str, value: str
):
    client = _VaultClient()
    writer = OciVaultSecretWriter(lambda: client, lambda: _Models)

    with pytest.raises(VaultSecretWriteError):
        writer.put(secret_ocid, value)

    assert client.read_ids == []
    assert client.updated is None


def test_writer_refuses_secret_that_is_not_active():
    client = _VaultClient(lifecycle_state="PENDING_DELETION")
    writer = OciVaultSecretWriter(lambda: client, lambda: _Models)

    with pytest.raises(VaultSecretWriteError, match="não está ativo"):
        writer.put(SECRET_OCID, "synthetic-value")

    assert client.updated is None


def test_writer_redacts_provider_exception_and_secret_value():
    secret_value = "synthetic-token-that-must-not-escape"

    class FailingClient(_VaultClient):
        def update_secret(self, **_kwargs):
            raise RuntimeError(f"request contained {secret_value}")

    writer = OciVaultSecretWriter(lambda: FailingClient(), lambda: _Models)

    with pytest.raises(VaultSecretWriteError) as error:
        writer.put(SECRET_OCID, secret_value)

    assert secret_value not in str(error.value)
    assert error.value.__cause__ is None
