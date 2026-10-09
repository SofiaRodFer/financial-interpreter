import json
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from financial_interpreter.api.desktop_shell import (
    create_desktop_shell,
    validate_api_url,
)
from financial_interpreter.entrypoints import desktop


@pytest.mark.parametrize('url', [
    'http://api.test', 'https://user:password@api.test', 'https://api.test/path',
    'https://api.test?token=hidden', 'https://api.test#hidden', 'https://api.test:0',
    'https://api.test:70000', 'https://api.test\\other', 'https://api.test\n', 123,
])
def test_desktop_rejects_insecure_or_credential_bearing_endpoints(url):
    with pytest.raises(ValueError):
        validate_api_url(url)


def test_shell_serves_local_assets_but_no_local_financial_endpoints(monkeypatch):
    monkeypatch.setitem(sys.modules, 'financial_interpreter.api.app', None)
    with TestClient(create_desktop_shell('https://api.example.test/'),
                    base_url='http://127.0.0.1:9999') as client:
        page = client.get('/')
        assert page.status_code == 200
        assert '<meta name="financial-api-base" content="https://api.example.test">' in page.text
        assert '<main class="shell" hidden>' in page.text
        assert '<script src="/static/app.js' not in page.text
        assert 'currentViewTitle' in page.text
        documents = client.get('/documents/').text
        assert 'id="root"' in documents and 'financial-api-base' in documents
        assert client.get('/static/app.js').status_code == 200
        assert client.get('/static/documents/navigation.js').status_code == 200
        assert client.get('/api/health').json()['mode'] == 'desktop-remote'
        assert client.get('/api/transactions').status_code == 404
        assert client.get('/', headers={'Host': 'attacker.test'}).status_code == 400


def test_desktop_configuration_is_public_and_does_not_load_dotenv(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, 'APP_SUPPORT', tmp_path)
    monkeypatch.delenv('FINANCIAL_REMOTE_API_URL', raising=False)
    (tmp_path / 'desktop.json').write_text(json.dumps({'api_url': 'https://api.example.test'}))
    assert desktop._remote_api_url() == 'https://api.example.test'
    monkeypatch.setenv('FINANCIAL_REMOTE_API_URL', 'http://invalid.test')
    with pytest.raises(ValueError):
        desktop._remote_api_url()


def test_remote_server_does_not_import_local_backend(monkeypatch):
    monkeypatch.setitem(sys.modules, 'financial_interpreter.api.app', None)
    monkeypatch.setattr(desktop, '_server_is_ready', lambda port: True)
    configured = []
    def config(app, **kwargs):
        configured.append(app)
        return app
    monkeypatch.setitem(sys.modules, 'uvicorn', SimpleNamespace(
        Config=config, Server=lambda app: SimpleNamespace(run=lambda: None)))
    server, thread = desktop._start_server(9000, 'https://api.example.test')
    thread.join(timeout=1)
    assert configured and server


def test_remote_mode_never_reuses_existing_local_server(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, '_prepare_environment', lambda: None)
    monkeypatch.setattr(desktop, '_remote_api_url', lambda: 'https://api.example.test')
    monkeypatch.setattr(desktop, '_requested_port', lambda: 8765)
    monkeypatch.setattr(desktop, '_server_is_ready', lambda port: True)
    monkeypatch.setattr(desktop, '_port_is_available', lambda port: False)
    monkeypatch.setattr(desktop, '_free_port', lambda: 9000)
    monkeypatch.setattr(desktop, '_start_server', lambda port, api: (
        calls.append((port, api)) or SimpleNamespace(should_exit=False), None))
    monkeypatch.setitem(sys.modules, 'webview', SimpleNamespace(
        create_window=lambda *a, **kw: None, start=lambda **kw: None))
    desktop.main()
    assert calls == [(9000, 'https://api.example.test')]
