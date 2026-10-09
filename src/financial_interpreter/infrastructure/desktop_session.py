"""Native-only session storage, isolated from financial/integration credentials."""

import hashlib
import re
import threading
from urllib.parse import urlsplit


class NativeSessionStore:
    """Use Security.framework in-process: never pass tokens in command arguments."""

    def __init__(self):
        import Security
        self._security = Security

    def _query(self, key):
        s = self._security
        return {s.kSecClass: s.kSecClassGenericPassword,
                s.kSecAttrService: "financial-interpreter.desktop-session",
                s.kSecAttrAccount: key}

    def get(self, key):
        s = self._security
        status, value = s.SecItemCopyMatching(
            {**self._query(key), s.kSecReturnData: True, s.kSecMatchLimit: s.kSecMatchLimitOne}, None)
        if status == s.errSecItemNotFound:
            return None
        if status:
            raise RuntimeError("Não foi possível acessar a sessão no Chaves do macOS")
        return bytes(value).decode("utf-8")

    def set(self, key, value):
        s = self._security
        data = {s.kSecValueData: value.encode("utf-8")}
        status = s.SecItemUpdate(self._query(key), data)
        if status == s.errSecItemNotFound:
            status, _ = s.SecItemAdd({**self._query(key), **data}, None)
        if status:
            raise RuntimeError("Não foi possível salvar a sessão no Chaves do macOS")

    def delete(self, key):
        s = self._security
        status = s.SecItemDelete(self._query(key))
        if status not in (0, s.errSecItemNotFound):
            raise RuntimeError("Não foi possível remover a sessão do Chaves do macOS")


class DesktopSessionBridge:
    """Expose only session storage to the trusted local desktop document."""

    def __init__(self, api_origin, page_url, current_url, store=None):
        self._scope = hashlib.sha256(api_origin.encode()).hexdigest()
        self._page_url = page_url
        self._current_url = current_url
        self._store = store
        self._lock = threading.Lock()

    def _key(self, key):
        current = self._current_url()
        if current != self._page_url:
            expected = urlsplit(self._page_url)
            actual = urlsplit(current) if isinstance(current, str) else None
            if (actual is None or expected.scheme != "http" or expected.hostname != "127.0.0.1"
                    or actual.scheme != expected.scheme or actual.netloc != expected.netloc
                    or actual.path not in {"/", "/documents/"} or actual.fragment):
                raise RuntimeError("Acesso à sessão permitido somente na janela do app")
        if not isinstance(key, str) or not re.fullmatch(r"sb-[a-zA-Z0-9_-]{1,180}", key):
            raise ValueError("Chave de sessão inválida")
        if self._store is None:
            self._store = NativeSessionStore()
        return self._scope + ":" + key

    def session_get(self, key):
        with self._lock:
            key = self._key(key)
            return self._store.get(key)

    def session_set(self, key, value):
        if not isinstance(value, str) or len(value.encode("utf-8")) > 65536:
            raise ValueError("Sessão inválida")
        with self._lock:
            key = self._key(key)
            self._store.set(key, value)

    def session_remove(self, key):
        with self._lock:
            key = self._key(key)
            self._store.delete(key)
