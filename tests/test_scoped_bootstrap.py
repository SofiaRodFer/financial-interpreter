from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.modules.authentication import AuthenticatedPrincipal


@pytest.mark.parametrize("runtime_mode", ["local", "hosted"])
def test_scoped_api_never_initializes_local_storage_or_integrations(
    monkeypatch, tmp_path, runtime_mode
):
    from financial_interpreter.api import app as web
    from financial_interpreter.bootstrap import local_documents, local_finance

    def forbidden(*_args, **_kwargs):
        raise AssertionError("request-scoped startup touched local infrastructure")

    owner = UUID("a0a1a2a3-a4a5-46a7-88a9-000000000001")
    owners = []

    class Verifier:
        def verify(self, token):
            return AuthenticatedPrincipal(owner)

    class Finance:
        def accounts(self, principal):
            owners.append(principal.owner_id)
            return []

        def transaction_health_service(self, principal):
            owners.append(principal.owner_id)
            return SimpleNamespace(
                summarize=lambda: SimpleNamespace(
                    transaction_count=0, pending_count=0, exportable_count=0
                )
            )

    monkeypatch.setattr(
        web.Settings,
        "from_env",
        lambda: Settings(
            runtime_mode=runtime_mode, database_path=tmp_path / "must-not-exist.sqlite"
        ),
    )
    for name in (
        "TransactionStore",
        "MacOSKeychain",
        "PluggyApiConnector",
        "MeuPluggyBrowserConnector",
        "GoogleSheetsClient",
    ):
        monkeypatch.setattr(web, name, forbidden)
    monkeypatch.setattr(local_finance, "LocalFinanceServices", forbidden)
    monkeypatch.setattr(local_documents, "mount_local_documents", forbidden)
    with TestClient(
        create_app(finance_service_factory=Finance(), auth_verifier=Verifier())
    ) as client:
        assert client.get("/api/accounts").status_code == 401
        headers = {"Authorization": "Bearer synthetic-token"}
        assert client.get("/api/accounts", headers=headers).json() == {"items": []}
        assert client.get("/api/health", headers=headers).status_code == 200
        assert client.get("/api/documents/status", headers=headers).status_code == 503
    assert owners == [owner, owner]
    assert not list(tmp_path.iterdir())
