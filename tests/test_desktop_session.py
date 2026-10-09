import pytest

from financial_interpreter.infrastructure.desktop_session import DesktopSessionBridge
from financial_interpreter.infrastructure.keychain import MemorySecretStore


def test_reopen_rotation_logout_and_api_isolation():
    store = MemorySecretStore()
    def bridge(api='https://api.test'):
        return DesktopSessionBridge(api, 'http://127.0.0.1:9000/',
                                    lambda: 'http://127.0.0.1:9000/', store)
    key = 'sb-project-auth-token'
    bridge().session_set(key, 'synthetic-first')
    assert bridge().session_get(key) == 'synthetic-first'
    assert bridge('https://other.test').session_get(key) is None
    bridge().session_set(key, 'synthetic-rotated')
    assert bridge().session_get(key) == 'synthetic-rotated'
    bridge().session_remove(key)
    assert bridge().session_get(key) is None


@pytest.mark.parametrize('url', ['https://evil.test', 'http://127.0.0.1:9001/',
                                'http://127.0.0.1:9000/other', 'http://attacker@127.0.0.1:9000/',
                                'http://127.0.0.1:9000/#untrusted', None])
def test_external_navigation_cannot_access_native_session(url):
    bridge = DesktopSessionBridge('https://api.test', 'http://127.0.0.1:9000/',
                                  lambda: url, MemorySecretStore())
    for action in [lambda: bridge.session_get('sb-test'),
                   lambda: bridge.session_set('sb-test', 'synthetic'),
                   lambda: bridge.session_remove('sb-test')]:
        with pytest.raises(RuntimeError):
            action()


def test_namespace_and_payload_limits():
    bridge = DesktopSessionBridge('https://api.test', 'local', lambda: 'local', MemorySecretStore())
    with pytest.raises(ValueError):
        bridge.session_get('google-oauth')
    with pytest.raises(ValueError):
        bridge.session_set('sb-test', 'x' * 65537)


def test_keychain_failure_does_not_fall_back_to_plain_storage():
    class LockedStore:
        def get(self, key):
            raise RuntimeError('Keychain unavailable')
    bridge = DesktopSessionBridge('https://api.test', 'local', lambda: 'local', LockedStore())
    with pytest.raises(RuntimeError, match='Keychain unavailable'):
        bridge.session_get('sb-test')


@pytest.mark.parametrize('url', ['http://127.0.0.1:9000/?view=analysis', 'http://127.0.0.1:9000/documents/'])
def test_finance_and_documents_share_native_session_on_same_local_origin(url):
    store = MemorySecretStore()
    bridge = DesktopSessionBridge('https://api.test', 'http://127.0.0.1:9000/', lambda: url, store)
    bridge.session_set('sb-test', 'synthetic')
    assert bridge.session_get('sb-test') == 'synthetic'
    bridge.session_remove('sb-test')
    assert bridge.session_get('sb-test') is None
