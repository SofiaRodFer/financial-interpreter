import pytest
from fastapi.testclient import TestClient

from financial_interpreter.api import app as web
from financial_interpreter.bootstrap import hosted
from financial_interpreter.bootstrap.settings import Settings


def configuration(monkeypatch):
    refs = {
        "FINANCE_DATABASE_SECRET_OCID": "ocid1.vaultsecret.oc1.syntheticfinance",
        "DOCUMENTS_DATABASE_SECRET_OCID": "ocid1.vaultsecret.oc1.syntheticdocuments",
        "DOCUMENT_STAGING_NAMESPACE": "syntheticnamespace",
        "DOCUMENT_STAGING_BUCKET": "synthetic-bucket",
    }
    for key, value in refs.items():
        monkeypatch.setenv(key, value)
    return Settings(
        runtime_mode="hosted",
        supabase_auth_url="https://synthetic.supabase.co",
        supabase_auth_publishable_key="sb_publishable_synthetic",
    )


@pytest.mark.parametrize("desktop_clients", [True, False])
def test_hosted_boots_with_two_vault_references_and_protected_document_api(monkeypatch, desktop_clients):
    monkeypatch.setenv("FINANCIAL_DESKTOP_CLIENTS", "1" if desktop_clients else "0")
    settings = configuration(monkeypatch)
    requested = []

    class Secrets:
        def get(self, ocid):
            requested.append(ocid)
            database = "finance" if ocid.endswith("finance") else "documents"
            return f"postgresql://runtime:synthetic@{database}.example.test:5432/postgres?sslmode=verify-full"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("hosted startup opened local infrastructure")

    monkeypatch.setattr(web.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(web, "TransactionStore", forbidden)
    monkeypatch.setattr(web, "MacOSKeychain", forbidden)
    monkeypatch.setattr(hosted, "OciVaultSecretReader", Secrets)
    with TestClient(web.create_app()) as client:
        for path in (
            "/api/transactions",
            "/api/accounts",
            "/api/documents/status",
            "/api/document-intakes/missing",
        ):
            assert client.get(path).status_code == 401
        origin = "http://127.0.0.1:9000"
        denied = client.get("/api/documents/status", headers={"Origin": origin})
        assert denied.status_code == 401
        assert denied.headers.get("access-control-allow-origin") == (origin if desktop_clients else None)
        malicious = client.get("/api/documents/status", headers={"Origin": "http://127.0.0.1.evil.test:9000"})
        assert "access-control-allow-origin" not in malicious.headers
        preflight = client.options("/api/documents/status", headers={
            "Origin": origin, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization,Content-Type"})
        assert preflight.status_code == (200 if desktop_clients else 401)
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert health.headers["cache-control"] == "no-store"
        config = client.get("/auth/client-config").json()
        assert config["required"] and config["configured"]
        assert client.get("/documents/").status_code == 200
    assert requested == [
        "ocid1.vaultsecret.oc1.syntheticfinance",
        "ocid1.vaultsecret.oc1.syntheticdocuments",
    ]


def test_missing_hosted_configuration_fails_before_reading_secrets(monkeypatch):
    for key in (
        "FINANCE_DATABASE_SECRET_OCID",
        "DOCUMENTS_DATABASE_SECRET_OCID",
        "DOCUMENT_STAGING_NAMESPACE",
        "DOCUMENT_STAGING_BUCKET",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match="FINANCE_DATABASE_SECRET_OCID"):
        hosted.build_hosted_services(Settings(runtime_mode="hosted"))


def test_hosted_composition_redacts_secret_provider_failures(monkeypatch):
    settings = configuration(monkeypatch)

    class Secrets:
        def get(self, _ocid):
            raise ValueError("do-not-expose-provider-secret")

    monkeypatch.setattr(hosted, "OciVaultSecretReader", Secrets)
    with pytest.raises(RuntimeError) as raised:
        hosted.build_hosted_services(settings)
    assert "do-not-expose" not in str(raised.value)


def test_hosted_settings_do_not_read_dotenv(monkeypatch):
    from financial_interpreter.bootstrap import settings as config

    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("hosted runtime loaded a developer dotenv")

    monkeypatch.setattr(config, "load_dotenv", forbidden)
    assert config.Settings.from_env().runtime_mode == "hosted"


def test_hosted_composes_optional_owner_bound_pluggy_from_vault(monkeypatch):
    import json

    settings = configuration(monkeypatch)
    owner = 'a0a1a2a3-a4a5-46a7-88a9-000000000001'
    item = 'a0a1a2a3-a4a5-46a7-88a9-000000000002'
    monkeypatch.setenv('FINANCIAL_ALLOWED_OWNER_ID', owner)
    monkeypatch.setenv('PLUGGY_CREDENTIALS_SECRET_OCID', 'synthetic-pluggy-reference')
    requested = []

    class Secrets:
        def get(self, ref):
            requested.append(ref)
            if ref == 'synthetic-pluggy-reference':
                return json.dumps({'owner_id': owner, 'client_id': 'synthetic-client',
                                   'client_secret': 'synthetic-secret', 'item_ids': [item]})
            return 'postgresql://runtime:synthetic@database.example.test:5432/postgres?sslmode=verify-full'

    monkeypatch.setattr(hosted, 'OciVaultSecretReader', Secrets)
    services = hosted.build_hosted_services(settings)
    assert services.pluggy.config.item_ids == (item,)
    assert requested[-1] == 'synthetic-pluggy-reference'
    assert len(requested) == 3
