"""Local desktop assets; hosted mode never constructs local domain services."""

from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware


def validate_api_url(value: str) -> str:
    if not isinstance(value, str) or "\\" in value or any(c.isspace() for c in value):
        raise ValueError("Origem da API remota inválida")
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("A API remota exige uma origem HTTPS, sem credenciais ou caminho")
    # Validate malformed ports without ever including configuration in errors.
    try:
        if url.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("Porta da API remota inválida") from None
    return value.rstrip("/")


def create_desktop_shell(api_url: str) -> FastAPI:
    api_url = validate_api_url(api_url)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    assets = Path(__file__).resolve().parents[1] / "static" / "documents"
    app.mount("/static/documents", StaticFiles(directory=assets, check_dir=False))

    @app.get("/api/health")
    def health():
        return {"status": "ok", "mode": "desktop-remote"}

    @app.get("/", response_class=HTMLResponse)
    @app.get("/documents/", response_class=HTMLResponse)
    def interface():
        page = assets / "index.html"
        if not page.is_file():
            raise HTTPException(503, "Compile a interface documental antes de abrir o app")
        meta = f'<meta name="financial-api-base" content="{escape(api_url, quote=True)}">'
        return HTMLResponse(page.read_text().replace("</head>", meta + "</head>"),
                            headers={"Cache-Control": "no-store"})

    return app
