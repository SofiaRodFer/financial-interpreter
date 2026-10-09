import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from financial_interpreter.bootstrap import hosted
from financial_interpreter.bootstrap.hosted_finance_integrations import (
    build_hosted_pluggy,
)
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.modules.authentication import AuthenticatedPrincipal

OWNER = 'a0a1a2a3-a4a5-46a7-88a9-000000000001'
ITEM = 'a0a1a2a3-a4a5-46a7-88a9-000000000002'
BUNDLE = {'owner_id': OWNER, 'client_id': 'synthetic-client', 'client_secret': 'synthetic-secret', 'item_ids': [ITEM]}


def reader(bundle):
    return SimpleNamespace(get=lambda ref: json.dumps(bundle))


def test_optional_pluggy_does_not_read_vault():
    def forbidden(_ref):
        raise AssertionError('unused secret read')
    assert build_hosted_pluggy(SimpleNamespace(get=forbidden), None, None) is None


def test_owner_bound_bundle_uses_only_official_api_and_redacts_repr():
    connector = build_hosted_pluggy(reader({**BUNDLE, 'api_url': 'https://evil.example'}), 'ref', OWNER)
    assert connector.config.api_url == 'https://api.pluggy.ai'
    assert connector.config.item_ids == (ITEM,)
    assert connector.config.client_secret == BUNDLE['client_secret']
    assert BUNDLE['client_secret'] not in repr(connector.config)


@pytest.mark.parametrize('owner,bundle', [
    (None, BUNDLE), ('invalid', BUNDLE), (ITEM, BUNDLE),
    (OWNER, {**BUNDLE, 'client_secret': ''}),
    (OWNER, {**BUNDLE, 'item_ids': []}),
    (OWNER, {**BUNDLE, 'item_ids': ['invalid']}),
    (OWNER, {**BUNDLE, 'item_ids': ITEM}),
    (OWNER, {**BUNDLE, 'owner_id': ITEM}),
])
def test_bad_configuration_fails_closed_without_values(owner, bundle):
    with pytest.raises(RuntimeError) as error:
        build_hosted_pluggy(reader(bundle), 'ref', owner)
    assert 'synthetic-secret' not in str(error.value)
    assert OWNER not in str(error.value)
    assert error.value.__suppress_context__


def test_provider_errors_redacted():
    def failed(_ref):
        raise RuntimeError('synthetic-secret')
    with pytest.raises(RuntimeError, match='Configuração Pluggy hosted inválida') as error:
        build_hosted_pluggy(SimpleNamespace(get=failed), 'ref', OWNER)
    assert 'synthetic-secret' not in str(error.value)


@pytest.mark.parametrize('failure', [False, True])
def test_hosted_sync_wires_connector_to_authenticated_finance_service(monkeypatch, failure):
    from financial_interpreter.api import app as web
    received = []
    connector = build_hosted_pluggy(reader(BUNDLE), 'ref', OWNER)

    class Sync:
        async def sync(self, actual, *, mode, fallback):
            received.append((actual, mode, fallback))
            if failure:
                raise RuntimeError('synthetic-secret')
            return SimpleNamespace(status='synchronized', count=1, message='ok', source='api')

    class Finance:
        def transaction_sync_service(self, principal):
            assert principal.owner_id == UUID(OWNER)
            return Sync()

    services = SimpleNamespace(
        auth=SimpleNamespace(verify=lambda token: AuthenticatedPrincipal(UUID(OWNER))),
        finance=Finance(), targets=object(), reads=object(), classifications=object(),
        groups=object(), intakes=object(), moves=object(), pluggy=connector,
    )
    monkeypatch.setattr(web.Settings, 'from_env', lambda: Settings(runtime_mode='hosted'))
    monkeypatch.setattr(hosted, 'build_hosted_services', lambda settings: services)
    with TestClient(web.create_app()) as client:
        assert client.post('/api/sync').status_code == 401
        response = client.post('/api/sync', headers={'Authorization': 'Bearer synthetic'})
        assert response.status_code == (502 if failure else 200)
        assert 'synthetic-secret' not in response.text
        if not failure:
            assert response.json()['count'] == 1
    assert received == [(connector, 'api', None)]
