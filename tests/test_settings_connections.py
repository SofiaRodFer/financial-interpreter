import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.settings_connections import (
    InvalidConnectionSelection,
    SettingsConnectionTestService,
)


class GoogleChecker:
    def __init__(self, *, metadata=None, error=None):
        self.metadata = metadata or {"properties": {"title": "Planilha de teste"}}
        self.error = error
        self.calls = 0

    def test_connection(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.metadata


class PluggyChecker:
    def __init__(self, *, result=None, error=None):
        self.result = result or {"status": "ok", "message": "Credenciais aceitas"}
        self.error = error
        self.calls = 0

    async def test_connection(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def test_connection_test_checks_both_integrations_and_preserves_result_shape():
    google = GoogleChecker()
    pluggy = PluggyChecker()

    result = asyncio.run(
        SettingsConnectionTestService().test("all", google=google, pluggy=pluggy)
    )

    assert result == {
        "status": "ok",
        "items": [
            {
                "service": "google",
                "status": "ok",
                "message": "Planilha acessível: Planilha de teste",
            },
            {
                "service": "pluggy",
                "status": "ok",
                "message": "Credenciais aceitas",
            },
        ],
    }
    assert google.calls == 1
    assert pluggy.calls == 1


def test_unconfigured_integrations_remain_reported_without_failing_overall_status():
    result = asyncio.run(SettingsConnectionTestService().test("all", google=None, pluggy=None))

    assert result["status"] == "ok"
    assert [item["status"] for item in result["items"]] == [
        "not_configured",
        "not_configured",
    ]


def test_provider_error_is_reported_and_does_not_abort_other_checks():
    result = asyncio.run(
        SettingsConnectionTestService().test(
            "all",
            google=GoogleChecker(error=RuntimeError("sheets test error")),
            pluggy=PluggyChecker(),
        )
    )

    assert result["status"] == "error"
    assert result["items"][0]["message"] == "sheets test error"
    assert result["items"][1]["status"] == "ok"


def test_pluggy_without_connection_test_keeps_configured_source_fallback():
    result = asyncio.run(
        SettingsConnectionTestService().test("pluggy", google=None, pluggy=object())
    )

    assert result == {
        "status": "ok",
        "items": [
            {"service": "pluggy", "status": "ok", "message": "Fonte Pluggy configurada"}
        ],
    }


def test_invalid_integration_selection_is_rejected():
    with pytest.raises(InvalidConnectionSelection):
        asyncio.run(SettingsConnectionTestService().test("drive", google=None, pluggy=None))


def test_connection_test_route_keeps_invalid_selection_as_http_400(tmp_path):
    settings = Settings(
        database_path=tmp_path / "finance.sqlite3",
        documents_database_path=tmp_path / "documents.sqlite3",
        documents_root=Path(tmp_path / "documents"),
    )
    store = TransactionStore(settings.database_path)
    with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
        app = create_app(store=store, secret_store=MemorySecretStore())
    endpoint = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == "/api/settings/test"
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(endpoint(SimpleNamespace(service="drive")))

    assert error.value.status_code == 400
    assert error.value.detail == "Serviço de conexão inválido"
