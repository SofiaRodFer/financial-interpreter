"""Janela nativa macOS para a aplicação web local."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

HOST = "127.0.0.1"
APP_SUPPORT = Path.home() / "Library" / "Application Support" / "Financial Interpreter"


def _project_root() -> Path | None:
    override = os.getenv("FINANCIAL_INTERPRETER_PROJECT_ROOT")
    if override:
        return Path(override).expanduser().resolve()

    executable = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    candidates = [executable.parent, *executable.parents]
    for candidate in candidates:
        if (candidate / ".env").exists() and (candidate / "config").exists():
            return candidate
    return None


def _prepare_environment() -> None:
    """Preserva o modo de desenvolvimento e dá um diretório estável ao app empacotado."""
    project_root = _project_root()
    if project_root is not None:
        os.chdir(project_root)
        env_file = project_root / ".env"
        os.environ.setdefault("FINANCIAL_INTERPRETER_ENV_FILE", str(env_file))
        return

    APP_SUPPORT.mkdir(parents=True, exist_ok=True)
    env_file = APP_SUPPORT / ".env"
    if env_file.exists():
        os.environ.setdefault("FINANCIAL_INTERPRETER_ENV_FILE", str(env_file))
    os.environ.setdefault("FINANCIAL_DATABASE_PATH", str(APP_SUPPORT / "financial_interpreter.sqlite3"))
    os.environ.setdefault(
        "PLAYWRIGHT_USER_DATA_DIR",
        str(APP_SUPPORT / "playwright" / "meu-pluggy"),
    )
    os.environ.setdefault(
        "GOOGLE_CREDENTIALS_FILE",
        str(APP_SUPPORT / "config" / "google-credentials.json"),
    )
    os.chdir(APP_SUPPORT)


def _health_url(port: int) -> str:
    return f"http://{HOST}:{port}/api/health"


def _server_is_ready(port: int) -> bool:
    try:
        with urlopen(_health_url(port), timeout=0.4) as response:
            return response.status == 200
    except (OSError, URLError, TimeoutError):
        return False


def _port_is_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        return probe.connect_ex((HOST, port)) != 0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def _requested_port() -> int | None:
    """Usa uma porta fixa apenas quando ela foi escolhida explicitamente.

    Isso preserva a possibilidade de anexar a um servidor de desenvolvimento,
    mas evita que o aplicativo nativo reutilize por engano um processo antigo
    servido na porta padrão 8765.
    """
    value = os.getenv("FINANCIAL_INTERPRETER_PORT")
    return int(value) if value else None


def _remote_api_url() -> str | None:
    value = os.getenv("FINANCIAL_REMOTE_API_URL")
    config = APP_SUPPORT / "desktop.json"
    if value is None and config.is_file():
        value = json.loads(config.read_text()).get("api_url")
    if not value:
        return None
    from financial_interpreter.api.desktop_shell import validate_api_url

    return validate_api_url(value)


def _start_server(port: int, remote_api_url: str | None = None):
    import uvicorn

    if remote_api_url:
        from financial_interpreter.api.desktop_shell import create_desktop_shell

        application = create_desktop_shell(remote_api_url)
    else:
        from financial_interpreter.api.app import create_app

        application = create_app(initialize_local_documents=True)

    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host=HOST,
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    thread = threading.Thread(target=server.run, name="financial-interpreter-server", daemon=True)
    thread.start()
    for _ in range(100):
        if _server_is_ready(port):
            return server, thread
        time.sleep(0.1)
    server.should_exit = True
    thread.join(timeout=3)
    raise RuntimeError("A aplicação não respondeu no tempo esperado")


def main() -> None:
    _prepare_environment()
    remote_api_url = _remote_api_url()

    try:
        import webview
    except ImportError as exc:  # pragma: no cover - exercised only without desktop extra
        raise SystemExit(
            "A janela nativa requer as dependências desktop. "
            "Execute: python -m pip install -e '.[desktop]'"
        ) from exc

    requested_port = _requested_port()
    port = requested_port or _free_port()
    owns_server = False
    server = None
    thread = None

    if remote_api_url is None and requested_port is not None and _server_is_ready(port):
        pass
    else:
        if not _port_is_available(port):
            port = _free_port()
        server, thread = _start_server(port, remote_api_url)
        owns_server = True

    page_url = f"http://{HOST}:{port}/"
    bridge = None
    if remote_api_url:
        from financial_interpreter.infrastructure.desktop_session import (
            DesktopSessionBridge,
        )

        bridge = DesktopSessionBridge(remote_api_url, page_url, lambda: window.get_current_url())
    window = webview.create_window(
        "Interpretador Financeiro",
        page_url,
        js_api=bridge,
        width=1440,
        height=920,
        min_size=(1024, 680),
    )
    try:
        webview.start(debug=False)
    finally:
        if owns_server and server is not None:
            server.should_exit = True
            if thread is not None:
                thread.join(timeout=5)


if __name__ == "__main__":  # pragma: no cover
    main()
