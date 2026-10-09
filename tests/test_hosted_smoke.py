import importlib.util
from pathlib import Path
from urllib.error import HTTPError

import pytest

spec = importlib.util.spec_from_file_location(
    'hosted_smoke', Path(__file__).resolve().parents[1] / 'packaging/containers/smoke_hosted.py'
)
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


@pytest.mark.parametrize('status', [200, 403, 500])
def test_smoke_rejects_missing_or_wrong_auth_protection(monkeypatch, status):
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass

    def open_url(url, **kwargs):
        if url.endswith('/healthz') or status == 200:
            return Response()
        raise HTTPError(url, status, 'error', {}, None)

    monkeypatch.setattr(smoke, 'urlopen', open_url)
    with pytest.raises(RuntimeError):
        smoke.check_api()


def test_provider_failure_is_redacted_and_independent_ocr_still_runs(monkeypatch, capsys):
    monkeypatch.setattr(smoke, 'check_api', lambda: None)
    def fail(): raise RuntimeError('secret-provider-response-must-not-escape')
    monkeypatch.setattr(smoke, 'check_databases', fail)
    completed = []
    monkeypatch.setattr(smoke, 'check_ocr', lambda: completed.append('ocr'))
    assert smoke.main() == 1
    assert completed == ['ocr']
    output = capsys.readouterr().out
    assert 'secret-provider' not in output
    assert '"check": "databases", "ok": false' in output


def test_database_smoke_checks_client_tls_without_pooler_backend_assumptions(monkeypatch):
    import sys
    from types import SimpleNamespace

    from financial_interpreter.infrastructure import oci_vault

    statements = []
    connections = []
    class Connection:
        info = SimpleNamespace(get_parameters=lambda: {'sslmode': 'verify-full'})
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, sql):
            statements.append(sql)
            return SimpleNamespace(fetchone=lambda: (1,))

    def connect(dsn, **kwargs):
        assert kwargs['sslmode'] == 'verify-full'
        assert kwargs['sslrootcert'] == '/public/ca.crt'
        connections.append(dsn)
        return Connection()

    monkeypatch.setitem(sys.modules, 'psycopg', SimpleNamespace(connect=connect))
    monkeypatch.setattr(oci_vault, 'OciVaultSecretReader',
                        lambda: SimpleNamespace(get=lambda ref: 'synthetic-' + ref))
    monkeypatch.setenv('FINANCE_DATABASE_SECRET_OCID', 'finance-ref')
    monkeypatch.setenv('DOCUMENTS_DATABASE_SECRET_OCID', 'documents-ref')
    monkeypatch.setenv('POSTGRES_SSL_ROOT_CERT', '/public/ca.crt')
    smoke.check_databases()
    assert connections == ['synthetic-finance-ref', 'synthetic-documents-ref']
    assert statements == ['SET TRANSACTION READ ONLY', 'SET LOCAL ROLE fi_app', 'SELECT 1'] * 2
