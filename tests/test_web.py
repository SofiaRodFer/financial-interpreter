import asyncio
import hashlib
import io
import sqlite3
import unittest
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient

from financial_interpreter.api.app import _LazyASGIApp, create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.connectors.bradesco import BradescoPDFParser
from financial_interpreter.connectors.google_sheets import (
    GoogleSheetsClient,
    GoogleSheetsConfig,
)
from financial_interpreter.infrastructure.database import DocumentsDatabase
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.authentication import AuthenticatedPrincipal
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.normalization import normalize_transaction
from tests.test_google_sheets import FakeService


def isolated_app(**kwargs):
    kwargs.setdefault("secret_store", MemorySecretStore())
    return create_app(**kwargs)


def local_request():
    return SimpleNamespace(state=SimpleNamespace())


@dataclass
class FakeResult:
    status: str
    records: list[dict]
    message: str = ""


class WebApplicationTests(unittest.TestCase):
    def test_desktop_document_initialization_preserves_finance_and_is_idempotent(self):
        for separate in (False, True):
            with self.subTest(separate=separate), TemporaryDirectory() as directory:
                root = Path(directory)
                settings = Settings(database_path=root / "finance.sqlite3",
                    documents_database_path=root / "documents.sqlite3" if separate else None)
                store = TransactionStore(settings.database_path)
                store.set_setting("synthetic-marker", "preserved")
                document_path = settings.documents_database_path or settings.database_path
                with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                    for attempt in range(2):
                        app = isolated_app(store=store, initialize_local_documents=True)
                        with TestClient(app) as client:
                            self.assertTrue(client.get("/api/documents/status").json()["ready"])
                            self.assertEqual(client.get("/api/health").status_code, 200)
                        self.assertEqual(store.get_setting("synthetic-marker"), "preserved")
                        backups = list((root / "backups").glob("documents-migration-*.sqlite3"))
                        self.assertEqual(len(backups), 0 if separate else 1)
                with sqlite3.connect(document_path) as connection:
                    self.assertEqual(connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0], len(DocumentsDatabase(document_path).migration_files()))
                if separate:
                    with sqlite3.connect(settings.database_path) as connection:
                        self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='schema_migrations'").fetchone())

    def test_hosted_mode_fails_closed_before_opening_local_databases(self):
        with patch("financial_interpreter.api.app.Settings.from_env", return_value=Settings(runtime_mode="hosted")), patch(
            "financial_interpreter.api.app.TransactionStore",
            side_effect=AssertionError("hosted mode must not open the local SQLite store"),
        ):
            with self.assertRaisesRegex(RuntimeError, "request-scoped PostgreSQL composition"):
                create_app(secret_store=MemorySecretStore())

    def test_auth_client_config_is_public_only_when_scoped_api_is_authenticated(self):
        class Verifier:
            def verify(self, _token):
                return AuthenticatedPrincipal(
                    owner_id=UUID("a0a1a2a3-a4a5-46a7-88a9-000000000001")
                )

        for key, configured in (
            ("sb_publishable_synthetic", True),
            ("sb_secret_synthetic", False),
        ):
            with self.subTest(configured=configured), TemporaryDirectory() as directory:
                settings = Settings(
                    database_path=Path(directory) / "synthetic.sqlite3",
                    supabase_auth_url="https://synthetic-project.supabase.co",
                    supabase_auth_publishable_key=key,
                )
                with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                    app = create_app(
                        store=TransactionStore(settings.database_path),
                        secret_store=MemorySecretStore(),
                        auth_verifier=Verifier(),
                        finance_service_factory=object(),
                    )
                with TestClient(app) as client:
                    response = client.get("/auth/client-config")

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                body = response.json()
                self.assertTrue(body["required"])
                self.assertEqual(body["configured"], configured)
                self.assertEqual(
                    body["publishable_key"], key if configured else None
                )
                self.assertEqual(
                    body["url"],
                    settings.supabase_auth_url if configured else None,
                )

    def test_auth_client_config_disables_login_for_local_mode(self):
        with TemporaryDirectory() as directory:
            settings = Settings(database_path=Path(directory) / "synthetic.sqlite3")
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = create_app(
                    store=TransactionStore(settings.database_path),
                    secret_store=MemorySecretStore(),
                )
            with TestClient(app) as client:
                response = client.get("/auth/client-config")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "required": False,
                "configured": False,
                "url": None,
                "publishable_key": None,
            },
        )

    def test_request_scoped_factory_disables_local_only_api_operations(self):
        class Verifier:
            def verify(self, _token):
                return AuthenticatedPrincipal(
                    owner_id=UUID("a0a1a2a3-a4a5-46a7-88a9-000000000001")
                )

        with TemporaryDirectory() as directory:
            settings = Settings(database_path=Path(directory) / "synthetic.sqlite3")
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = create_app(
                    store=TransactionStore(settings.database_path),
                    secret_store=MemorySecretStore(),
                    auth_verifier=Verifier(),
                    finance_service_factory=object(),
                )

        endpoints = {
            (route.path, method): route.endpoint
            for route in app.routes
            if hasattr(route, "endpoint")
            for method in route.methods or ()
        }
        cases = {
            ("/api/settings", "GET"): (),
            ("/api/settings", "PUT"): (SimpleNamespace(values={}, secrets={}),),
            ("/api/backup", "POST"): (),
            ("/api/settings/test", "POST"): (SimpleNamespace(service="all"),),
            ("/api/settings/google/reauthorize", "POST"): (),
            ("/api/import/bradesco", "POST"): (),
        }
        for route, arguments in cases.items():
            with self.subTest(route=route), self.assertRaises(HTTPException) as raised:
                result = endpoints[route](*arguments)
                if asyncio.iscoroutine(result):
                    asyncio.run(result)
            self.assertEqual(raised.exception.status_code, 503)

    def test_scoped_document_factory_requires_scoped_financial_factory(self):
        with patch(
            "financial_interpreter.api.app.Settings.from_env", return_value=Settings()
        ), patch(
            "financial_interpreter.api.app.TransactionStore",
            side_effect=AssertionError("the local financial database must not open"),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "also require request-scoped financial services"
            ):
                create_app(
                    auth_verifier=object(),
                    document_target_service_factory=object(),
                )

    def test_drive_move_factory_requires_authentication_and_financial_scope(self):
        with patch(
            "financial_interpreter.api.app.Settings.from_env", return_value=Settings()
        ):
            with self.assertRaisesRegex(
                RuntimeError, "requires authenticated middleware"
            ):
                create_app(
                    document_read_service_factory=object(),
                    drive_move_plan_service_factory=object(),
                )
            with self.assertRaisesRegex(
                RuntimeError, "also require request-scoped financial services"
            ):
                create_app(
                    auth_verifier=object(),
                    document_read_service_factory=object(),
                    drive_move_plan_service_factory=object(),
                )

    def test_request_scoped_factory_disables_local_document_routers(self):
        class Verifier:
            def verify(self, _token):
                return AuthenticatedPrincipal(
                    owner_id=UUID("a0a1a2a3-a4a5-46a7-88a9-000000000001")
                )

        class DocumentsMustNotBeRead:
            def is_ready(self):
                raise AssertionError("scoped mode must not inspect local documents")

        class DriveMustNotBeRead:
            def status(self):
                raise AssertionError("scoped mode must not inspect local Drive state")

        with TemporaryDirectory() as directory:
            settings = Settings(
                database_path=Path(directory) / "finance.sqlite3",
                documents_database_path=Path(directory) / "documents.sqlite3",
            )
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = create_app(
                    secret_store=MemorySecretStore(),
                    auth_verifier=Verifier(),
                    finance_service_factory=object(),
                    document_service=DocumentsMustNotBeRead(),
                    drive_test_service=DriveMustNotBeRead(),
                )

        with TestClient(app) as client:
            for path in (
                "/api/documents/status",
                "/api/documents/configuration/status",
                "/api/documents/drive-test/status",
            ):
                with self.subTest(path=path):
                    response = client.get(
                        path,
                        headers={"Authorization": "Bearer synthetic-test-token"},
                    )
                    self.assertEqual(response.status_code, 503)

    def test_transaction_listing_composes_service_from_authenticated_owner(self):
        class EmptyListingService:
            def list_transactions(self, *_args, **_kwargs):
                return []

        class ReadServiceFactory:
            def accounts(self, principal):
                principals.append(principal)
                return []

            def transaction_listing(self, principal):
                principals.append(principal)
                return EmptyListingService()

            def transaction_detail(self, _principal):
                raise AssertionError("detail service is not used by this test")

            def account_alias_service(self, _principal):
                raise AssertionError("alias service is not used by this test")

            def transaction_tag_service(self, _principal):
                raise AssertionError("tag service is not used by this test")

        owner_id = UUID("a0a1a2a3-a4a5-46a7-88a9-000000000001")
        principals = []

        class Verifier:
            def verify(self, _token):
                return AuthenticatedPrincipal(owner_id=owner_id)

        with TemporaryDirectory() as directory:
            settings = Settings(database_path=Path(directory) / "synthetic.sqlite3")
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = create_app(
                    secret_store=MemorySecretStore(),
                    auth_verifier=Verifier(),
                    finance_service_factory=ReadServiceFactory(),
                )

        endpoint = next(
            route.endpoint
            for route in app.routes
            if getattr(route, "path", None) == "/api/transactions"
        )
        principal = AuthenticatedPrincipal(owner_id=owner_id)
        response = endpoint(
            request=SimpleNamespace(state=SimpleNamespace(principal=principal)),
            start=None,
            end=None,
            include_suggestions=False,
        )

        self.assertEqual(response, {"items": []})
        accounts_endpoint = next(
            route.endpoint
            for route in app.routes
            if getattr(route, "path", None) == "/api/accounts"
        )
        self.assertEqual(
            accounts_endpoint(
                request=SimpleNamespace(state=SimpleNamespace(principal=principal))
            ),
            {"items": []},
        )
        self.assertEqual(principals, [principal, principal])

    def test_transaction_listing_refuses_to_compose_without_verified_principal(self):
        class EmptyListingService:
            def list_transactions(self, *_args, **_kwargs):
                return []

        class ReadServiceFactory:
            def accounts(self, _principal):
                return []

            def transaction_listing(self, _principal):
                return EmptyListingService()

            def transaction_detail(self, _principal):
                raise AssertionError("detail service is not used by this test")

            def account_alias_service(self, _principal):
                raise AssertionError("alias service is not used by this test")

            def transaction_tag_service(self, _principal):
                raise AssertionError("tag service is not used by this test")

        with TemporaryDirectory() as directory:
            settings = Settings(database_path=Path(directory) / "synthetic.sqlite3")
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = create_app(
                    secret_store=MemorySecretStore(),
                    auth_verifier=object(),
                    finance_service_factory=ReadServiceFactory(),
                )

        endpoint = next(
            route.endpoint
            for route in app.routes
            if getattr(route, "path", None) == "/api/transactions"
        )
        with self.assertRaises(HTTPException) as raised:
            endpoint(request=local_request(), start=None, end=None)
        self.assertEqual(raised.exception.status_code, 401)

    def test_asgi_entrypoint_defers_composition_until_first_request(self):
        calls = []
        received_scopes = []

        class Recorder:
            async def __call__(self, scope, _receive, _send):
                received_scopes.append(scope)

        def factory():
            calls.append("created")
            return Recorder()

        application = _LazyASGIApp(factory)
        self.assertEqual(calls, [])
        asyncio.run(application({"type": "http"}, None, None))
        asyncio.run(application({"type": "http"}, None, None))
        self.assertEqual(calls, ["created"])
        self.assertEqual(len(received_scopes), 2)


class FailingApiConnector:
    async def sync(self):
        raise RuntimeError("API indisponível no teste")


class WorkingBrowserConnector:
    async def sync(self):
        return FakeResult(
            status="synchronized",
            records=[
                {
                    "date": "2026-08-30",
                    "description": "Fallback",
                    "amount": "10.00",
                    "direction": "debit",
                }
            ],
        )


class WorkingApiConnector:
    def __init__(self):
        self.calls = 0

    async def sync(self):
        self.calls += 1
        return FakeResult(
            status="synchronized",
            records=[
                {
                    "date": "2026-08-30",
                    "description": "API principal",
                    "amount": "12.00",
                    "direction": "debit",
                }
            ],
        )


class GuardBrowserConnector:
    def __init__(self):
        self.calls = 0

    async def sync(self):
        self.calls += 1
        raise AssertionError("O fallback não deveria ser chamado")


class WebTests(unittest.TestCase):
    def test_account_alias_route_uses_account_service_and_keeps_validation_status(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/accounts/{account_id}/alias"
            )

            result = endpoint(
                "new-account",
                SimpleNamespace(alias=" Conta principal "),
                http_request=local_request(),
            )

            self.assertEqual(result["account_id"], "new-account")
            self.assertEqual(result["alias"], "Conta principal")
            self.assertEqual(store.get_account("new-account"), result)
            with self.assertRaises(HTTPException) as invalid:
                endpoint("  ", SimpleNamespace(alias="alias"), http_request=local_request())
            self.assertEqual(invalid.exception.status_code, 400)

    def test_google_sheets_reauthorization_keeps_success_and_http_errors(self):
        class ReauthorizableSheets:
            def __init__(self, *, error=None):
                self.error = error
                self.calls = []

            def reauthorize(self):
                self.calls.append("reauthorize")
                if self.error:
                    raise self.error

            def test_connection(self):
                self.calls.append("test_connection")
                return {"properties": {"title": "Planilha sintética"}}

        def endpoint_for(directory, sheets_client):
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(
                    store=store,
                    sheets_client=sheets_client,
                    pluggy_connector=object(),
                )
            return next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/settings/google/reauthorize"
            )

        with TemporaryDirectory() as directory:
            client = ReauthorizableSheets()
            result = endpoint_for(directory, client)()
            self.assertEqual(
                result,
                {"status": "reauthorized", "spreadsheet": "Planilha sintética"},
            )
            self.assertEqual(client.calls, ["reauthorize", "test_connection"])

        with TemporaryDirectory() as directory:
            with self.assertRaises(HTTPException) as missing:
                endpoint_for(directory, None)()
            self.assertEqual(missing.exception.status_code, 503)

        with TemporaryDirectory() as directory:
            client = ReauthorizableSheets(error=RuntimeError("synthetic OAuth failure"))
            with self.assertRaises(HTTPException) as failure:
                endpoint_for(directory, client)()
            self.assertEqual(failure.exception.status_code, 502)

    def test_app_composes_document_routes_against_configured_separate_database(self):
        with TemporaryDirectory() as directory:
            financial_path = Path(directory) / "financial.sqlite3"
            documents_path = Path(directory) / "documents.sqlite3"
            settings = Settings(
                database_path=financial_path,
                documents_database_path=documents_path,
            )
            store = TransactionStore(financial_path)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())

            self.assertIn("/api/documents/status", app.openapi()["paths"])
            DocumentsDatabase(documents_path).apply_migrations()

            with sqlite3.connect(financial_path) as financial:
                self.assertIsNone(
                    financial.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_blobs'"
                    ).fetchone()
                )
            with sqlite3.connect(documents_path) as documents:
                self.assertIsNotNone(
                    documents.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_blobs'"
                    ).fetchone()
                )

    def test_uploaded_bradesco_reimport_corrects_same_id_and_updates_existing_sheet_row(self):
        content = b"same-pdf-content"
        document_id = f"bradesco-upload:{hashlib.sha256(content).hexdigest()}"
        text = "Data Descrição Valor R$\nNacionais em Reais (R$)\n05/06 LOJA(03/05) 120,00\nLançamentos Total\n"

        def parsed(*args, **kwargs):
            return BradescoPDFParser().parse_text(text, source_name=kwargs["document_id"], page_number=1, year=2026)

        records = parsed(document_id=document_id)
        records[0]["date"] = "2026-06-05"
        records[0]["raw"]["uploaded_filename"] = "fatura-2026.pdf"
        for key in ("purchase_date", "installment_number", "total_installments"):
            records[0].pop(key)
        for key in ("purchase_date", "installment_month_offset"):
            records[0]["raw"].pop(key)
        legacy = replace(normalize_transaction(records[0], source="bradesco_pdf", account_id="bradesco-card"),
                         id="original-bradesco", classification_origin="manual", category="Compras gerais",
                         expense_category="Despesas adicionais", transaction_category="Outros",
                         transaction_subcategory="Compras gerais")
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            store.upsert(legacy)
            store.set_tags(legacy.id, ["preservada"])
            rows = []
            sheets = GoogleSheetsClient(MemorySecretStore(), GoogleSheetsConfig("test", Path("unused.json")))
            sheets._service = FakeService(rows)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, sheets_client=sheets, pluggy_connector=object())
            endpoints = {route.path: route.endpoint for route in app.routes if hasattr(route, "endpoint")}
            export = SimpleNamespace(transaction_ids=[legacy.id])
            self.assertEqual(
                endpoints["/api/export"](
                    export,
                    http_request=local_request(),
                )["inserted"],
                1,
            )
            exported_at = store.get(legacy.id).exported_at
            with patch("financial_interpreter.api.app.BradescoPDFParser.parse", side_effect=parsed):
                result = asyncio.run(endpoints["/api/import/bradesco/files"](
                    request=SimpleNamespace(state=SimpleNamespace()),
                    files=[UploadFile(io.BytesIO(content), filename="fatura-2026.pdf")], password=None))
                self.assertEqual((result["inserted"], result["updated"], result["corrected_dates"]), (0, 1, 1))
                self.assertTrue(Path(result["backup_path"]).is_file())
                self.assertEqual(len(store.list()), 1)
                fixed = store.get(legacy.id)
                self.assertEqual(fixed.occurred_on, date(2026, 9, 5))
                self.assertEqual(fixed.purchase_date, "2026-06-05")
                self.assertEqual(fixed.classification_origin, "manual")
                self.assertEqual(fixed.exported_at, exported_at)
                self.assertEqual(store.list_tags(legacy.id), ["preservada"])
                repeated = asyncio.run(endpoints["/api/import/bradesco/files"](
                    request=SimpleNamespace(state=SimpleNamespace()),
                    files=[UploadFile(io.BytesIO(content), filename="fatura-2026.pdf")], password=None))
                self.assertEqual((repeated["updated"], repeated["unchanged"]), (0, 1))
            preview = endpoints["/api/export/preview"](
                export,
                http_request=local_request(),
            )
            self.assertEqual((preview["inserted"], preview["updated"]), (0, 1))
            self.assertEqual(
                endpoints["/api/export"](
                    export,
                    http_request=local_request(),
                )["updated"],
                1,
            )
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][rows[0].index("id")], legacy.id)
            self.assertEqual(rows[1][rows[0].index("data")], (date(2026, 9, 5)-date(1899, 12, 30)).days)
            self.assertEqual(rows[1][rows[0].index("data_compra")], "2026-06-05")
            self.assertEqual(
                endpoints["/api/export/preview"](
                    export,
                    http_request=local_request(),
                )["unchanged"],
                1,
            )

    def test_local_bradesco_import_also_repairs_existing_transactions(self):
        text = "Data Descrição Valor R$\nNacionais em Reais (R$)\n05/06 LOJA(03/05) 120,00\nLançamentos Total\n"
        records = BradescoPDFParser().parse_text(text, source_name="fatura-2026.pdf", page_number=1, year=2026)
        current = normalize_transaction(records[0], source="bradesco_pdf", account_id="bradesco-card")
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            old = replace(current, occurred_on=date(2026, 6, 5), occurred_at="2026-06-05", purchase_date=None,
                          installment_number=None, total_installments=None, status="excluded", excluded=True)
            store.upsert(old)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", None)=="/api/import/bradesco")
            with patch("financial_interpreter.api.app.Path.glob", return_value=[Path("docs-local/fatura-2026.pdf")]), \
                 patch("financial_interpreter.api.app.BradescoPDFParser.parse", return_value=records):
                result = endpoint(password=None)
            self.assertEqual(result["corrected_dates"], 1)
            self.assertEqual(store.get(old.id).occurred_on, date(2026, 9, 5))
            self.assertTrue(store.get(old.id).excluded)
            self.assertEqual(store.get(old.id).status, "excluded")

    def test_export_preview_matches_incremental_sync_with_alias_and_exclusions(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            item = Transaction(id="tx", source="manual", account_id="card", occurred_on=date(2026, 8, 1),
                               description="Compra", amount=Decimal("-100"), classification_origin="manual",
                               expense_category="Despesas adicionais", transaction_category="Outros",
                               transaction_subcategory="Compras gerais")
            store.upsert(item)
            store.save_account({"account_id": "card", "source": "manual", "api_name": "Original", "alias": "Meu cartão"})
            rows = []
            sheets = GoogleSheetsClient(MemorySecretStore(), GoogleSheetsConfig("test", Path("unused.json")))
            sheets._service = FakeService(rows)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, sheets_client=sheets, pluggy_connector=object())
            endpoints = {route.path: route.endpoint for route in app.routes if hasattr(route, "endpoint")}
            request = SimpleNamespace(transaction_ids=[item.id])
            review = endpoints["/api/transactions"](
                request=local_request(), start=None, end=None, include_suggestions=False
            )
            self.assertEqual(review["items"][0]["sheet_sync_status"], "not_exported")
            self.assertEqual(
                endpoints["/api/export/preview"](
                    request,
                    http_request=local_request(),
                )["inserted"],
                1,
            )
            self.assertEqual(rows, [])
            self.assertIsNone(store.get(item.id).exported_at)
            self.assertEqual(
                endpoints["/api/export"](
                    request,
                    http_request=local_request(),
                )["inserted"],
                1,
            )
            self.assertEqual(rows[1][rows[0].index("conta_nome")], "Meu cartão")
            self.assertEqual(store.get(item.id).status, "pending")
            self.assertEqual(rows[1][rows[0].index("status")], "pending")
            review = endpoints["/api/transactions"](
                request=local_request(), start=None, end=None, include_suggestions=False
            )
            self.assertEqual(review["items"][0]["status"], "pending")
            self.assertEqual(review["items"][0]["sheet_sync_status"], "synced")
            self.assertEqual(
                endpoints["/api/export/preview"](
                    request,
                    http_request=local_request(),
                )["unchanged"],
                1,
            )
            self.assertEqual(
                endpoints["/api/export"](
                    request,
                    http_request=local_request(),
                )["unchanged"],
                1,
            )
            # A provider refresh must not remove an explicitly included row.
            store.upsert(replace(item, excluded=True, status="excluded", classification_origin="system"))
            self.assertFalse(store.get(item.id).excluded)
            self.assertEqual(
                endpoints["/api/export/preview"](request, http_request=local_request())["unchanged"],
                1,
            )
            store.upsert(replace(store.get(item.id), excluded=True, status="excluded"), preserve_local=False)
            review = endpoints["/api/transactions"](
                request=local_request(), start=None, end=None, include_suggestions=False
            )
            self.assertEqual(review["items"][0]["sheet_sync_status"], "needs_update")
            self.assertEqual(
                endpoints["/api/export/preview"](
                    request,
                    http_request=local_request(),
                )["updated"],
                1,
            )
            self.assertEqual(
                endpoints["/api/export"](
                    request,
                    http_request=local_request(),
                )["updated"],
                1,
            )
            self.assertEqual(rows[1][rows[0].index("desconsiderada")], "sim")
            self.assertEqual(store.get(item.id).status, "excluded")
            review = endpoints["/api/transactions"](
                request=local_request(), start=None, end=None, include_suggestions=False
            )
            self.assertEqual(review["items"][0]["sheet_sync_status"], "synced")
            self.assertEqual(
                endpoints["/api/export/preview"](
                    request,
                    http_request=local_request(),
                )["unchanged"],
                1,
            )

    def test_export_of_derived_child_keeps_transaction_and_sheet_status_separate(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            item = Transaction(
                id="split-child",
                source="derived",
                account_id="card",
                occurred_on=date(2026, 8, 1),
                description="Parte da compra",
                amount=Decimal("-40"),
                status="pending",
                parent_id="split-parent",
                classification_origin="manual",
                expense_category="Despesas adicionais",
                transaction_category="Outros",
                transaction_subcategory="Compras gerais",
            )
            store.upsert(item)
            rows = []
            sheets = GoogleSheetsClient(MemorySecretStore(), GoogleSheetsConfig("test", Path("unused.json")))
            sheets._service = FakeService(rows)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, sheets_client=sheets, pluggy_connector=object())
            endpoints = {route.path: route.endpoint for route in app.routes if hasattr(route, "endpoint")}

            result = endpoints["/api/export"](
                SimpleNamespace(transaction_ids=[item.id]),
                http_request=local_request(),
            )

            self.assertEqual(result["inserted"], 1)
            self.assertEqual(store.get(item.id).status, "pending")
            self.assertEqual(store.get(item.id).parent_id, "split-parent")
            self.assertEqual(rows[1][rows[0].index("status")], "pending")
            review = endpoints["/api/transactions"](
                request=local_request(), start=None, end=None, include_suggestions=False
            )
            self.assertEqual(review["items"][0]["sheet_sync_status"], "synced")

    def test_classification_accepts_income_and_investment_catalog_paths(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            store.upsert_many(
                [
                    Transaction(
                        id="salary",
                        source="pluggy_api",
                        account_id="picpay",
                        occurred_on=date(2026, 9, 4),
                        description="Pagamento de salário recebido",
                        amount=Decimal("8570.55"),
                    ),
                    Transaction(
                        id="investment",
                        source="pluggy_api",
                        account_id="nubank",
                        occurred_on=date(2026, 9, 4),
                        description="Aplicação RDB",
                        amount=Decimal("-1000"),
                    ),
                ]
            )
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/transactions/{transaction_id}/classification"
            )

            endpoint(
                "salary",
                SimpleNamespace(
                    expense_category="Receitas",
                    transaction_category="Receitas",
                    transaction_subcategory="Salário",
                ),
                http_request=local_request(),
            )
            endpoint(
                "investment",
                SimpleNamespace(
                    expense_category="Investimentos",
                    transaction_category="Investimentos",
                    transaction_subcategory="Renda fixa",
                ),
                http_request=local_request(),
            )

            self.assertEqual(store.get("salary").transaction_subcategory, "Salário")
            self.assertEqual(store.get("investment").transaction_subcategory, "Renda fixa")

    def test_batch_classification_applies_spreadsheet_path_as_manual_choice(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            store.upsert_many(
                [
                    Transaction(
                        id=transaction_id,
                        source="pluggy_api",
                        account_id="card",
                        occurred_on=date(2026, 1, 10),
                        description=transaction_id,
                        amount=Decimal(amount),
                        source_category="Groceries",
                    )
                    for transaction_id, amount in (("first", "-70"), ("second", "-50"))
                ]
            )
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/transactions/classification/batch"
            )

            result = endpoint(
                SimpleNamespace(
                    transaction_ids=["first", "second", "first"],
                    expense_category="Despesas variáveis",
                    transaction_category="Habitação",
                    transaction_subcategory="Cachorro",
                ),
                http_request=local_request(),
            )

            self.assertEqual(result["count"], 2)
            for transaction_id in ("first", "second"):
                item = store.get(transaction_id)
                self.assertEqual(item.transaction_subcategory, "Cachorro")
                self.assertEqual(item.classification_origin, "manual")
                self.assertEqual(item.source_category, "Groceries")

    def test_transaction_detail_exposes_raw_data_tags_and_local_suggestions(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            known = Transaction(
                id="known-market",
                source="pluggy_api",
                account_id="card",
                occurred_on=date(2026, 8, 20),
                description="Bistek Supermercados",
                amount=Decimal("-90"),
                merchant_name="Bistek",
                expense_category="Despesas variáveis",
                transaction_category="Alimentação",
                transaction_subcategory="Supermercado",
                classification_origin="manual",
            )
            target = Transaction(
                id="new-market",
                source="pluggy_api",
                account_id="card",
                occurred_on=date(2026, 8, 30),
                description="Bistek loja 12",
                amount=Decimal("-42.50"),
                merchant_name="Bistek",
                raw={"transaction": {"id": "pluggy-1", "providerCode": "abc"}},
            )
            store.upsert_many([known, target])
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoints = {
                (route.path, method): route.endpoint
                for route in app.routes
                if hasattr(route, "endpoint")
                for method in route.methods or ()
            }

            tags = endpoints[("/api/transactions/{transaction_id}/tags", "PUT")](
                target.id,
                SimpleNamespace(tags=["mercado", "recorrente"]),
                http_request=local_request(),
            )
            detail = endpoints[("/api/transactions/{transaction_id}", "GET")](
                target.id, request=local_request()
            )

            self.assertEqual(tags["tags"], ["mercado", "recorrente"])
            self.assertEqual(detail["transaction"]["tags"], ["mercado", "recorrente"])
            self.assertEqual(detail["transaction"]["raw"]["transaction"]["id"], "pluggy-1")
            self.assertEqual(
                detail["suggestions"][0]["transaction_subcategory"], "Supermercado"
            )

    def test_transaction_detail_exposes_original_transactions_of_a_join(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            joined = Transaction(
                id="pizza-join",
                source="derived",
                account_id="multiple",
                occurred_on=date(2026, 8, 30),
                description="Pizza com reembolsos",
                amount=Decimal("-60"),
                kind="consolidated",
            )
            originals = [
                Transaction(
                    id="pizza-original",
                    source="pluggy_api",
                    account_id="card",
                    occurred_on=date(2026, 8, 30),
                    description="Pizzaria",
                    amount=Decimal("-120"),
                    parent_id=joined.id,
                    excluded=True,
                    status="consolidated",
                ),
                Transaction(
                    id="pizza-refund",
                    source="pluggy_api",
                    account_id="cash",
                    occurred_on=date(2026, 8, 30),
                    description="Reembolso pizza",
                    amount=Decimal("60"),
                    parent_id=joined.id,
                    excluded=True,
                    status="consolidated",
                ),
            ]
            store.upsert_many([joined, *originals])
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/transactions/{transaction_id}"
            )

            detail = endpoint(joined.id, request=local_request())

            self.assertEqual(
                [item["id"] for item in detail["related"]["children"]],
                ["pizza-original", "pizza-refund"],
            )
            self.assertIsNone(detail["related"]["parent"])

    def test_transaction_list_hides_originals_replaced_by_join_or_split(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            items = [
                Transaction(
                    id="joined-result",
                    source="derived",
                    account_id="multiple",
                    occurred_on=date(2026, 8, 30),
                    description="Resultado da junção",
                    amount=Decimal("-60"),
                    kind="consolidated",
                ),
                Transaction(
                    id="joined-original",
                    source="pluggy_api",
                    account_id="card",
                    occurred_on=date(2026, 8, 30),
                    description="Original juntada",
                    amount=Decimal("-100"),
                    status="consolidated",
                    excluded=True,
                ),
                Transaction(
                    id="split-original",
                    source="pluggy_api",
                    account_id="cash",
                    occurred_on=date(2026, 8, 30),
                    description="Original separada",
                    amount=Decimal("-120"),
                    status="split",
                    excluded=True,
                ),
                Transaction(
                    id="split-part",
                    source="derived",
                    account_id="cash",
                    occurred_on=date(2026, 8, 30),
                    description="Parte derivada",
                    amount=Decimal("-120"),
                    kind="split_part",
                ),
            ]
            store.upsert_many(items)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/transactions"
            )

            result = endpoint(request=local_request(), start=None, end=None)

            self.assertEqual(
                [item["id"] for item in result["items"]],
                ["joined-result", "split-part"],
            )

    def test_transaction_list_can_skip_expensive_suggestions(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            store.upsert_many(
                [
                    Transaction(
                        id="unclassified",
                        source="pluggy_api",
                        account_id="card",
                        occurred_on=date(2026, 8, 30),
                        description="Compra sem categoria",
                        amount=Decimal("-42"),
                    )
                ]
            )
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/transactions"
            )

            with patch(
                "financial_interpreter.modules.finance.transaction_listing.suggest_categories"
            ) as suggest:
                result = endpoint(
                    request=local_request(), start=None, end=None, include_suggestions=False
                )

            suggest.assert_not_called()
            self.assertEqual(result["items"][0]["smart_suggestions"], [])

    def test_app_repairs_legacy_manual_template_categories(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            store.upsert_many(
                [
                    Transaction(
                        id="legacy-benefit",
                        source="manual",
                        account_id="benefit-card",
                        occurred_on=date(2026, 9, 4),
                        description="Compra com benefício",
                        amount=Decimal("-12.27"),
                        category="Benefícios",
                        classification_origin="manual",
                        kind="manual",
                    ),
                    Transaction(
                        id="legacy-market",
                        source="manual",
                        account_id="benefit-card",
                        occurred_on=date(2026, 9, 4),
                        description="Compra no mercado",
                        amount=Decimal("-42.50"),
                        category="Supermercado",
                        classification_origin="manual",
                        kind="manual",
                    ),
                ]
            )

            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                isolated_app(store=store, pluggy_connector=object())

            benefit = store.get("legacy-benefit")
            market = store.get("legacy-market")
            self.assertEqual(
                (benefit.expense_category, benefit.transaction_category, benefit.transaction_subcategory),
                ("Receitas", "Receitas", "Benefícios"),
            )
            self.assertEqual(
                (market.expense_category, market.transaction_category, market.transaction_subcategory),
                ("Despesas variáveis", "Alimentação", "Supermercado"),
            )

    def test_settings_override_env_and_store_secrets_in_keychain(self):
        with TemporaryDirectory() as directory:
            base = Settings(database_path=Path(directory) / "db.sqlite3", google_sheets_id="from-env")
            store = TransactionStore(base.database_path)
            keychain = MemorySecretStore()
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=base):
                app = create_app(
                    store=store,
                    pluggy_connector=object(),
                    secret_store=keychain,
                )
            endpoints = {
                (route.path, method): route.endpoint
                for route in app.routes
                if hasattr(route, "endpoint")
                for method in route.methods or ()
            }
            endpoints[("/api/settings", "PUT")](
                SimpleNamespace(
                    values={
                        "google_sheets_id": "from-ui",
                        "google_drive_test_client_file": f"{directory}/drive-client.json",
                    },
                    secrets={"pluggy_client_secret": "secret-from-ui"},
                )
            )
            settings = endpoints[("/api/settings", "GET")]()
            by_key = {item["key"]: item for item in settings["items"]}
            self.assertEqual(by_key["google_sheets_id"]["value"], "from-ui")
            self.assertEqual(by_key["google_sheets_id"]["source"], "override")
            self.assertEqual(
                by_key["google_drive_test_client_file"]["value"],
                f"{directory}/drive-client.json",
            )
            self.assertEqual(by_key["google_drive_test_client_file"]["source"], "override")
            self.assertEqual(by_key["pluggy_client_secret"]["masked_value"], "••••••••")
            self.assertEqual(keychain.get("pluggy-client-secret"), "secret-from-ui")

    def test_create_app_uses_injected_secret_store_without_platform_keychain(self):
        with TemporaryDirectory() as directory:
            settings = Settings(database_path=Path(directory) / "db.sqlite3")
            store = TransactionStore(settings.database_path)
            secrets = MemorySecretStore()
            secrets.set("pluggy-client-secret", "synthetic-secret")
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings), patch(
                "financial_interpreter.api.app.MacOSKeychain",
                side_effect=AssertionError("injected app must not instantiate the platform keychain"),
            ):
                app = create_app(
                    store=store,
                    pluggy_connector=object(),
                    secret_store=secrets,
                )

            settings_endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/settings"
                and "GET" in (route.methods or ())
            )
            payload = settings_endpoint()
            pluggy_secret = next(
                item for item in payload["items"] if item["key"] == "pluggy_client_secret"
            )
            self.assertEqual(pluggy_secret["masked_value"], "••••••••")
            self.assertEqual(pluggy_secret["source"], "override")

    @staticmethod
    def settings(directory: str):
        profile = Path(directory) / "profile"
        profile.mkdir(exist_ok=True)
        return type(
            "TestSettings",
            (),
            {
                "database_path": Path(directory) / "db.sqlite3",
                "pluggy_api_url": "https://api.example.test",
                "pluggy_client_id": None,
                "pluggy_client_secret": None,
                "pluggy_item_ids": (),
                "playwright_user_data_dir": profile,
                "meu_pluggy_url": "https://meu.pluggy.ai/overview",
                "meu_pluggy_login_method": "code",
                "playwright_headless": True,
                "meu_pluggy_user_key": "email",
                "meu_pluggy_email": None,
                "meu_pluggy_password_key": "password",
                "meu_pluggy_password": None,
                "google_sheets_id": None,
            },
        )()

    def test_staged_classification_and_rules_use_only_local_decisions(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            store.upsert(
                Transaction(
                    id="tx-rule",
                    source="fixture",
                    account_id="account-1",
                    occurred_on=date(2026, 8, 30),
                    description="Compra Zaffari",
                    amount=Decimal("-42.50"),
                    source_category="Groceries",
                )
            )
            store.upsert(
                Transaction(
                    id="tx-manual",
                    source="fixture",
                    account_id="account-1",
                    occurred_on=date(2026, 8, 30),
                    description="Condomínio",
                    amount=Decimal("-1000"),
                )
            )
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoints = {
                route.path: route.endpoint for route in app.routes if hasattr(route, "endpoint")
            }

            created = endpoints["/api/classification-rules"](
                SimpleNamespace(
                    name="Supermercado",
                    match_type="contains",
                    pattern="Zaffari",
                    expense_category="Despesas variáveis",
                    transaction_category="Alimentação",
                    transaction_subcategory="Supermercado",
                ),
                http_request=local_request(),
            )
            list_rules_endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/classification-rules"
                and "GET" in (route.methods or set())
            )
            self.assertEqual(
                list_rules_endpoint(request=local_request())["items"],
                [created["rule"]],
            )
            duplicate = endpoints["/api/classification-rules"](
                SimpleNamespace(
                    name="Supermercado novamente",
                    match_type="contains",
                    pattern="Zaffari",
                    expense_category="Despesas variáveis",
                    transaction_category="Alimentação",
                    transaction_subcategory="Supermercado",
                ),
                http_request=local_request(),
            )
            self.assertFalse(duplicate["created"])

            update_rule = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/classification-rules/{rule_id}"
                and "PUT" in getattr(route, "methods", set())
            )
            updated = update_rule(
                created["rule"]["id"],
                SimpleNamespace(
                    name="Mercados e padarias",
                    conditions=[
                        SimpleNamespace(match_type="contains", pattern="Zaffari"),
                        SimpleNamespace(match_type="contains", pattern="Angeloni"),
                    ],
                    expense_category="Despesas variáveis",
                    transaction_category="Alimentação",
                    transaction_subcategory="Supermercado",
                ),
                http_request=local_request(),
            )
            self.assertTrue(updated["updated"])
            self.assertEqual(len(store.list_rules()[0].conditions), 2)
            self.assertEqual(duplicate["rule"]["id"], created["rule"]["id"])
            self.assertEqual(store.get("tx-rule").classification_origin, "rule")
            self.assertEqual(store.get("tx-rule").source_category, "Groceries")

            endpoints["/api/transactions/{transaction_id}/classification/transaction-category"](
                "tx-manual",
                SimpleNamespace(value="Habitação"),
                http_request=local_request(),
            )
            self.assertIsNone(store.get("tx-manual").expense_category)
            endpoints["/api/transactions/{transaction_id}/classification/expense-category"](
                "tx-manual",
                SimpleNamespace(value="Despesas fixas"),
                http_request=local_request(),
            )
            endpoints["/api/transactions/{transaction_id}/classification/subcategory"](
                "tx-manual",
                SimpleNamespace(value="Condomínio"),
                http_request=local_request(),
            )
            self.assertTrue(store.get("tx-manual").exportable)

            endpoints["/api/classification-rules/{rule_id}"](
                created["rule"]["id"], request=local_request()
            )
            self.assertIsNone(store.get("tx-rule").classification_origin)

    def test_manual_templates_and_category_are_available_to_manual_entries(self):
        with TemporaryDirectory() as directory:
            settings = self.settings(directory)
            store = TransactionStore(settings.database_path)
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = isolated_app(store=store, pluggy_connector=object())
            endpoints = {
                (route.path, method): route.endpoint
                for route in app.routes
                if hasattr(route, "endpoint")
                for method in route.methods or ()
            }

            template = endpoints[("/api/manual-templates", "POST")](
                SimpleNamespace(
                    name="PicPay benefício",
                    date=date(2026, 8, 31),
                    description="Compra no benefício",
                    direction="debit",
                    account_id="picpay-beneficio",
                    category='["Despesas variáveis", "Alimentação", "Supermercado"]',
                ),
                http_request=local_request(),
            )
            self.assertEqual(template["category"], '["Despesas variáveis", "Alimentação", "Supermercado"]')
            self.assertEqual(
                endpoints[("/api/manual-templates", "GET")](
                    http_request=local_request()
                )["items"][0]["name"],
                "PicPay benefício",
            )

            created = endpoints[("/api/transactions/manual", "POST")](
                SimpleNamespace(
                    date=date(2026, 8, 31),
                    description="Compra no benefício",
                    amount="42,50",
                    direction="debit",
                    account_id="picpay-beneficio",
                    category='["Despesas variáveis", "Alimentação", "Supermercado"]',
                ),
                http_request=local_request(),
            )
            self.assertEqual(created["category"], "Supermercado")
            created_transaction = store.get(created["id"])
            self.assertEqual(created_transaction.classification_origin, "manual")
            self.assertEqual(
                (
                    created_transaction.expense_category,
                    created_transaction.transaction_category,
                    created_transaction.transaction_subcategory,
                ),
                ("Despesas variáveis", "Alimentação", "Supermercado"),
            )

            endpoints[("/api/manual-templates/{template_id}", "DELETE")](
                template["id"], http_request=local_request()
            )
            self.assertEqual(
                endpoints[("/api/manual-templates", "GET")](
                    http_request=local_request()
                )["items"],
                [],
            )

    def test_sync_uses_browser_only_after_api_failure(self):
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "profile"
            profile.mkdir()
            settings = type(
                "TestSettings",
                (),
                {
                    "database_path": Path(directory) / "db.sqlite3",
                    "pluggy_api_url": "https://api.example.test",
                    "pluggy_client_id": "client",
                    "pluggy_client_secret": "secret",
                    "pluggy_item_ids": ("item-1",),
                    "playwright_user_data_dir": profile,
                    "meu_pluggy_url": "https://meu.pluggy.ai/overview",
                    "meu_pluggy_login_method": "code",
                    "playwright_headless": True,
                    "meu_pluggy_user_key": "email",
                    "meu_pluggy_email": None,
                    "meu_pluggy_password_key": "password",
                    "meu_pluggy_password": None,
                    "google_sheets_id": None,
                },
            )()
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings), patch(
                "financial_interpreter.api.app.PluggyApiConnector", return_value=FailingApiConnector()
            ), patch(
                "financial_interpreter.api.app.MeuPluggyBrowserConnector", return_value=WorkingBrowserConnector()
            ):
                app = isolated_app(store=TransactionStore(settings.database_path))
                route = next(route for route in app.routes if route.path == "/api/sync")
                result = asyncio.run(route.endpoint(http_request=local_request()))

            self.assertEqual(result["source"], "browser")
            self.assertIn("fallback", result["message"])
            self.assertEqual(len(TransactionStore(settings.database_path).list()), 1)

    def test_sync_does_not_call_browser_when_api_succeeds(self):
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "profile"
            profile.mkdir()
            settings = type(
                "TestSettings",
                (),
                {
                    "database_path": Path(directory) / "db.sqlite3",
                    "pluggy_api_url": "https://api.example.test",
                    "pluggy_client_id": "client",
                    "pluggy_client_secret": "secret",
                    "pluggy_item_ids": ("item-1",),
                    "playwright_user_data_dir": profile,
                    "meu_pluggy_url": "https://meu.pluggy.ai/overview",
                    "meu_pluggy_login_method": "code",
                    "playwright_headless": True,
                    "meu_pluggy_user_key": "email",
                    "meu_pluggy_email": None,
                    "meu_pluggy_password_key": "password",
                    "meu_pluggy_password": None,
                    "google_sheets_id": None,
                },
            )()
            api = WorkingApiConnector()
            browser = GuardBrowserConnector()
            keychain = MemorySecretStore()
            keychain.set("email", "user@example.test")
            store = TransactionStore(settings.database_path)
            store.upsert(
                Transaction(
                    id="legacy-fallback",
                    source="meu_pluggy",
                    account_id="legacy-account",
                    occurred_on=date(2026, 8, 29),
                    description="Cópia antiga do fallback",
                    amount=Decimal("99.00"),
                )
            )
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings), patch(
                "financial_interpreter.api.app.PluggyApiConnector", return_value=api
            ), patch(
                "financial_interpreter.api.app.MeuPluggyBrowserConnector", return_value=browser
            ), patch("financial_interpreter.api.app.MacOSKeychain", return_value=keychain):
                app = isolated_app(store=store)
                route = next(route for route in app.routes if route.path == "/api/sync")
                result = asyncio.run(route.endpoint(http_request=local_request()))

            self.assertEqual(result["source"], "api")
            self.assertEqual(api.calls, 1)
            self.assertEqual(browser.calls, 0)
            self.assertEqual({item.source for item in store.list()}, {"pluggy_api"})

    def test_request_scoped_sync_never_uses_browser_fallback(self):
        class RecordingSyncService:
            def __init__(self):
                self.mode = None
                self.fallback = object()

            async def sync(self, primary, *, mode, fallback=None):
                self.mode = mode
                self.fallback = fallback
                await primary.sync()

        owner_id = UUID("a0a1a2a3-a4a5-46a7-88a9-000000000009")
        principals = []
        service = RecordingSyncService()

        class SyncServiceFactory:
            def transaction_sync_service(self, principal):
                principals.append(principal)
                return service

        with TemporaryDirectory() as directory:
            profile = Path(directory) / "profile"
            profile.mkdir()
            settings = type(
                "TestSettings",
                (),
                {
                    "database_path": Path(directory) / "db.sqlite3",
                    "pluggy_api_url": "https://api.example.test",
                    "pluggy_client_id": "client",
                    "pluggy_client_secret": "secret",
                    "pluggy_item_ids": ("item-1",),
                    "playwright_user_data_dir": profile,
                    "meu_pluggy_url": "https://meu.pluggy.ai/overview",
                    "meu_pluggy_login_method": "code",
                    "playwright_headless": True,
                    "meu_pluggy_user_key": "email",
                    "meu_pluggy_email": None,
                    "meu_pluggy_password_key": "password",
                    "meu_pluggy_password": None,
                    "google_sheets_id": None,
                },
            )()
            browser = GuardBrowserConnector()
            with patch(
                "financial_interpreter.api.app.Settings.from_env", return_value=settings
            ), patch(
                "financial_interpreter.api.app.PluggyApiConnector",
                return_value=FailingApiConnector(),
            ), patch(
                "financial_interpreter.api.app.MeuPluggyBrowserConnector",
                return_value=browser,
            ):
                app = isolated_app(
                    finance_service_factory=SyncServiceFactory(),
                    auth_verifier=object(),
                    pluggy_connector=FailingApiConnector(),
                )
                route = next(route for route in app.routes if route.path == "/api/sync")
                with self.assertRaises(HTTPException) as raised:
                    asyncio.run(
                        route.endpoint(
                            http_request=SimpleNamespace(
                                state=SimpleNamespace(
                                    principal=AuthenticatedPrincipal(owner_id)
                                )
                            )
                        )
                    )

        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(service.mode, "api")
        self.assertIsNone(service.fallback)
        self.assertEqual(browser.calls, 0)
        self.assertEqual(principals, [AuthenticatedPrincipal(owner_id)])
