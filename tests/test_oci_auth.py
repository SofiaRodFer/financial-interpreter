import sys
from types import SimpleNamespace

import pytest

from financial_interpreter.infrastructure.oci_auth import (
    OciAuthenticationError,
    create_oci_client,
)


def test_default_uses_workload_identity_without_local_config(monkeypatch):
    monkeypatch.delenv("OCI_AUTH_MODE", raising=False)
    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")
    monkeypatch.setitem(
        sys.modules,
        "oci",
        SimpleNamespace(
            auth=SimpleNamespace(
                signers=SimpleNamespace(
                    InstancePrincipalsSecurityTokenSigner=lambda: "instance-signer"
                )
            )
        ),
    )
    assert create_oci_client(lambda config, **kwargs: (config, kwargs)) == (
        {},
        {"signer": "instance-signer"},
    )


def test_hosted_rejects_developer_credentials_before_loading_sdk(monkeypatch):
    monkeypatch.setenv("OCI_AUTH_MODE", "api_key")
    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")
    monkeypatch.setitem(sys.modules, "oci", None)
    with pytest.raises(OciAuthenticationError, match="identidade de instância"):
        create_oci_client(lambda *_args: None)


def test_local_session_token_is_passed_to_signer_not_output(monkeypatch, tmp_path):
    token = tmp_path / "token"
    token.write_text("synthetic-session-token")
    config = {
        "security_token_file": str(token),
        "key_file": "synthetic-private-key-file",
    }
    monkeypatch.setenv("OCI_AUTH_MODE", "security_token")
    monkeypatch.setenv("APP_RUNTIME_MODE", "local")
    captured = {}

    def signer(value, key):
        captured.update(token=value, key=key)
        return "session-signer"

    monkeypatch.setitem(
        sys.modules,
        "oci",
        SimpleNamespace(
            config=SimpleNamespace(from_file=lambda **_kwargs: config),
            signer=SimpleNamespace(
                load_private_key_from_file=lambda *_args: "private-key-in-memory"
            ),
            auth=SimpleNamespace(signers=SimpleNamespace(SecurityTokenSigner=signer)),
        ),
    )
    assert (
        create_oci_client(lambda config, **kwargs: kwargs)["signer"] == "session-signer"
    )
    assert captured == {
        "token": "synthetic-session-token",
        "key": "private-key-in-memory",
    }


def test_provider_errors_are_sanitized(monkeypatch):
    monkeypatch.setenv("OCI_AUTH_MODE", "api_key")
    monkeypatch.setenv("APP_RUNTIME_MODE", "local")

    def fail(**_kwargs):
        raise ValueError("private-key-content")

    monkeypatch.setitem(
        sys.modules, "oci", SimpleNamespace(config=SimpleNamespace(from_file=fail))
    )
    with pytest.raises(OciAuthenticationError) as raised:
        create_oci_client(lambda *_args: None)
    assert "private-key-content" not in str(raised.value)
