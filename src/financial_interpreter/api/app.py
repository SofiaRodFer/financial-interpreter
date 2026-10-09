import hashlib
import os
import threading
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

from financial_interpreter.api.finance_payloads import (
    _NO_ALIAS_OVERRIDE,
    _serialize,
    _serialize_template,
)
from financial_interpreter.api.models import (
    AccountAliasRequest,
    BatchClassificationRequest,
    CategoryUpdate,
    ClassificationRequest,
    ClassificationStageRequest,
    ConnectionTestRequest,
    ExclusionRuleRequest,
    ExportRequest,
    HistoryImportRequest,
    JoinRequest,
    ManualTemplateRequest,
    ManualTransactionRequest,
    RuleConditionRequest,
    RuleRequest,
    SettingsUpdate,
    SplitRequest,
    TagsRequest,
)
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.connectors.bradesco import BradescoPDFParser
from financial_interpreter.connectors.google_sheets import (
    GoogleSheetsClient,
    GoogleSheetsConfig,
)
from financial_interpreter.connectors.meu_pluggy import (
    InteractiveAuthenticationRequired,
    MeuPluggyBrowserConnector,
    MeuPluggyConfig,
)
from financial_interpreter.connectors.meu_pluggy_collector import MeuPluggyPageCollector
from financial_interpreter.connectors.pluggy_api import (
    PluggyApiConfig,
    PluggyApiConnector,
)
from financial_interpreter.connectors.sheet_history import parse_xlsx
from financial_interpreter.infrastructure.keychain import MacOSKeychain, SecretStore
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.authentication import (
    AccessTokenVerifier,
    APIAuthenticationMiddleware,
    AuthenticatedPrincipal,
)
from financial_interpreter.modules.documents.classification_service_factory import (
    DocumentClassificationServiceFactory,
)
from financial_interpreter.modules.documents.drive_move_service_factory import (
    DriveMovePlanServiceFactory,
)
from financial_interpreter.modules.documents.group_service_factory import (
    DocumentGroupServiceFactory,
)
from financial_interpreter.modules.documents.intake_service_factory import (
    DocumentIntakeServiceFactory,
)
from financial_interpreter.modules.documents.read_service_factory import (
    DocumentReadServiceFactory,
)
from financial_interpreter.modules.documents.service_factory import (
    DocumentTargetServiceFactory,
)
from financial_interpreter.modules.finance.bradesco_import import (
    BradescoImportDocumentError,
    BradescoImportFile,
)
from financial_interpreter.modules.finance.category_catalog import load_category_catalog
from financial_interpreter.modules.finance.classification import (
    InvalidClassificationPath,
    TransactionNotFound,
    TransactionsNotFound,
)
from financial_interpreter.modules.finance.classification_rules import (
    MATCH_TYPES,
    RuleCondition,
)
from financial_interpreter.modules.finance.csv_import import (
    CSVImportDocumentError,
    CSVImportFile,
)
from financial_interpreter.modules.finance.domain import (
    SplitPart,
)
from financial_interpreter.modules.finance.exclusion_rule_management import (
    ExclusionRuleNotFound,
    InvalidExclusionRule,
)
from financial_interpreter.modules.finance.historical_entries import (
    HistoricalEntriesService,
)
from financial_interpreter.modules.finance.manual_template_management import (
    ManualTemplateValidationError,
)
from financial_interpreter.modules.finance.manual_transaction import (
    ManualTransactionValidationError,
)
from financial_interpreter.modules.finance.rule_management import (
    ClassificationRuleNotFound,
    InvalidClassificationRule,
)
from financial_interpreter.modules.finance.service_factory import FinanceServiceFactory
from financial_interpreter.modules.finance.sheet_export import (
    TransactionSheetExportService,
)
from financial_interpreter.modules.finance.sheet_history_import import (
    GoogleSheetHistoryImportService,
)
from financial_interpreter.modules.finance.sheet_reconciliation import (
    HistoricalSheetReconciliationService,
    HistoryWorkbookError,
)
from financial_interpreter.modules.finance.transaction_composition import (
    TransactionCompositionNotFound,
    TransactionCompositionValidationError,
)
from financial_interpreter.modules.finance.transaction_detail import (
    TransactionDetailNotFound,
)
from financial_interpreter.modules.finance.transaction_lifecycle import (
    TransactionLifecycleNotFound,
)
from financial_interpreter.modules.finance.transaction_listing import (
    TransactionListingService,
)
from financial_interpreter.modules.finance.transaction_sync import (
    TransactionSyncService,
)
from financial_interpreter.modules.finance.transaction_tags import (
    TransactionTagsNotFound,
    TransactionTagsValidationError,
)
from financial_interpreter.modules.settings_connections import (
    InvalidConnectionSelection,
    SettingsConnectionTestService,
)
from financial_interpreter.modules.settings_management import (
    SettingsManagementService,
    UnallowedSecret,
    UnallowedSetting,
)
from financial_interpreter.modules.sheets_reauthorization import (
    GoogleSheetsNotConfigured,
    GoogleSheetsReauthorizationFailed,
    GoogleSheetsReauthorizationService,
)


class _LazyASGIApp:
    """Build the configured app on first ASGI request, not during module import."""

    def __init__(self, factory: Any) -> None:
        self._factory = factory
        self._app: Any | None = None
        self._lock = threading.Lock()

    def _get_app(self) -> Any:
        if self._app is None:
            with self._lock:
                if self._app is None:
                    self._app = self._factory()
        return self._app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await self._get_app()(scope, receive, send)


def create_app(
    *,
    initialize_local_documents: bool = False,
    store: TransactionStore | None = None,
    pluggy_connector: Any | None = None,
    sheets_client: GoogleSheetsClient | None = None,
    document_service: Any | None = None,
    drive_test_service: Any | None = None,
    secret_store: SecretStore | None = None,
    transaction_listing_service: TransactionListingService | None = None,
    finance_service_factory: FinanceServiceFactory | None = None,
    document_target_service_factory: DocumentTargetServiceFactory | None = None,
    document_classification_service_factory: DocumentClassificationServiceFactory
    | None = None,
    document_group_service_factory: DocumentGroupServiceFactory | None = None,
    document_intake_service_factory: DocumentIntakeServiceFactory | None = None,
    document_read_service_factory: DocumentReadServiceFactory | None = None,
    drive_move_plan_service_factory: DriveMovePlanServiceFactory | None = None,
    auth_verifier: AccessTokenVerifier | None = None,
):
    try:
        from fastapi import (
            FastAPI,
            File,
            Form,
            HTTPException,
            Query,
            Request,
            Response,
            UploadFile,
        )
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles
    except ImportError as exc:  # pragma: no cover - exercised only without project deps
        raise RuntimeError(
            "A UI requer as dependências do projeto. Execute pip install -e '.[dev]'"
        ) from exc

    base_settings = Settings.from_env()
    runtime_mode = getattr(base_settings, "runtime_mode", "local")
    if runtime_mode == "hosted":
        if any(value is not None for value in (
            store, secret_store, document_service, drive_test_service,
            pluggy_connector, sheets_client, transaction_listing_service,
        )):
            raise RuntimeError("Hosted request-scoped PostgreSQL composition rejects local overrides")
        if finance_service_factory is None:
            from financial_interpreter.bootstrap.hosted import build_hosted_services

            hosted = build_hosted_services(base_settings)
            auth_verifier = hosted.auth
            finance_service_factory = hosted.finance
            document_target_service_factory = hosted.targets
            document_read_service_factory = hosted.reads
            document_classification_service_factory = hosted.classifications
            document_group_service_factory = hosted.groups
            document_intake_service_factory = hosted.intakes
            drive_move_plan_service_factory = hosted.moves
            pluggy_connector = hosted.pluggy
    if runtime_mode not in {"local", "hosted"}:
        raise RuntimeError("APP_RUNTIME_MODE must be either 'local' or 'hosted'")
    if finance_service_factory is not None and auth_verifier is None:
        raise RuntimeError(
            "A request-scoped financial service requires authenticated middleware"
        )
    has_request_scoped_documents = (
        document_target_service_factory is not None
        or document_classification_service_factory is not None
        or document_group_service_factory is not None
        or document_intake_service_factory is not None
        or document_read_service_factory is not None
        or drive_move_plan_service_factory is not None
    )
    if (
        document_group_service_factory is not None
        or document_classification_service_factory is not None
        or document_intake_service_factory is not None
        or drive_move_plan_service_factory is not None
    ) and document_read_service_factory is None:
        raise RuntimeError(
            "Document write services require the request-scoped document read service"
        )
    if has_request_scoped_documents and auth_verifier is None:
        raise RuntimeError(
            "A request-scoped document service requires authenticated middleware"
        )
    if (
        has_request_scoped_documents and finance_service_factory is None
    ):
        raise RuntimeError(
            "Request-scoped document services also require request-scoped financial services"
        )

    category_catalog = load_category_catalog()

    def get_authenticated_principal(request: Request) -> AuthenticatedPrincipal:
        principal = getattr(request.state, "principal", None)
        if not isinstance(principal, AuthenticatedPrincipal):
            raise HTTPException(status_code=401, detail="Not authenticated")
        return principal

    def require_local_runtime(feature: str) -> None:
        if (
            runtime_mode != "local"
            or finance_service_factory is not None
            or document_target_service_factory is not None
            or document_classification_service_factory is not None
            or document_group_service_factory is not None
            or document_intake_service_factory is not None
            or document_read_service_factory is not None
            or drive_move_plan_service_factory is not None
        ):
            raise HTTPException(
                status_code=503,
                detail=f"{feature} ainda depende da configuração local do aplicativo",
            )

    local_documents_runtime_guard = partial(
        require_local_runtime, "O acervo documental local"
    )

    from financial_interpreter.bootstrap.local_finance import LocalFinanceServices

    bradesco_parser = BradescoPDFParser()
    local_finance = None
    keychain = secret_store
    settings = base_settings
    settings_management_service = None
    settings_connection_test_service = None
    google_sheets_reauthorization_service = None
    if finance_service_factory is None:
        store = store or TransactionStore(base_settings.database_path)
        local_finance = LocalFinanceServices(
            store, category_catalog, bradesco_parser, transaction_listing_service
        )
        store.exclude_system_autotransfers()
        store.exclude_system_card_bill_payments()
        keychain = secret_store if secret_store is not None else MacOSKeychain()
        settings_management_service = SettingsManagementService(store, keychain, base_settings)
        settings_connection_test_service = SettingsConnectionTestService()
        google_sheets_reauthorization_service = GoogleSheetsReauthorizationService()
        settings = settings_management_service.effective_settings

    def secret_value(field_name: str) -> str | None:
        return settings_management_service.secret_value(field_name)

    def rule_conditions_from_request(request: RuleRequest) -> tuple[RuleCondition, ...]:
        raw_conditions = getattr(request, "conditions", None) or [
            RuleConditionRequest(
                match_type=getattr(request, "match_type", None) or "",
                pattern=getattr(request, "pattern", None) or "",
            )
        ]
        conditions = tuple(
            RuleCondition(item.match_type, item.pattern.strip())
            for item in raw_conditions
            if item.pattern.strip()
        )
        if not conditions:
            raise HTTPException(status_code=400, detail="Informe ao menos uma condição da regra")
        if any(item.match_type not in MATCH_TYPES for item in conditions):
            raise HTTPException(status_code=400, detail="Tipo de correspondência inválido")
        return conditions

    pluggy_was_injected = pluggy_connector is not None
    sheets_was_injected = sheets_client is not None
    pluggy_mode = ("api" if runtime_mode == "hosted" else "injected") if pluggy_was_injected else None
    browser_fallback = None
    api_configured = False

    def configure_integrations() -> None:
        nonlocal api_configured, browser_fallback, pluggy_connector, pluggy_mode, sheets_client
        if not pluggy_was_injected:
            pluggy_connector = None
            browser_fallback = None
            pluggy_mode = None
            pluggy_client_id = getattr(settings, "pluggy_client_id", None)
            pluggy_client_secret = secret_value("pluggy_client_secret")
            pluggy_item_ids = getattr(settings, "pluggy_item_ids", ())
            api_configured = bool(
                pluggy_client_id and pluggy_client_secret and pluggy_item_ids
            )
            profile = getattr(settings, "playwright_user_data_dir", None)
            if profile and profile.exists():
                browser_fallback = MeuPluggyBrowserConnector(
                    keychain,
                    MeuPluggyConfig(
                        overview_url=getattr(settings, "meu_pluggy_url", MeuPluggyConfig().overview_url),
                        login_method=getattr(settings, "meu_pluggy_login_method", "code"),
                        user_data_dir=profile,
                        headless=getattr(settings, "playwright_headless", True),
                        user_key=getattr(settings, "meu_pluggy_user_key", "meu-pluggy-email"),
                        email=secret_value("meu_pluggy_email"),
                        password_key=getattr(settings, "meu_pluggy_password_key", "meu-pluggy-password"),
                        password=secret_value("meu_pluggy_password"),
                    ),
                    collector=MeuPluggyPageCollector(),
                )
            if api_configured:
                pluggy_connector = PluggyApiConnector(
                    PluggyApiConfig(
                        api_url=getattr(settings, "pluggy_api_url", "https://api.pluggy.ai"),
                        client_id=pluggy_client_id,
                        client_secret=pluggy_client_secret,
                        item_ids=pluggy_item_ids,
                    )
                )
                pluggy_mode = "api"
            elif browser_fallback is not None:
                pluggy_connector = browser_fallback
                browser_fallback = None
                pluggy_mode = "browser"
        if not sheets_was_injected:
            sheets_client = None
            sheets_id = getattr(settings, "google_sheets_id", None)
            if sheets_id:
                sheets_client = GoogleSheetsClient(
                    keychain,
                    GoogleSheetsConfig(
                        spreadsheet_id=sheets_id,
                        credentials_file=getattr(
                            settings, "google_credentials_file", Path("config/google-credentials.json")
                        ),
                        worksheet=getattr(settings, "google_worksheet", "Transacoes"),
                    ),
                )

    if finance_service_factory is None:
        configure_integrations()

    app = FastAPI(title="Interpretador Financeiro", version="0.1.0")
    if auth_verifier is not None:
        app.add_middleware(APIAuthenticationMiddleware, verifier=auth_verifier)
    if runtime_mode == "hosted" and os.getenv("FINANCIAL_DESKTOP_CLIENTS") == "1":
        from fastapi.middleware.cors import CORSMiddleware

        # Bearer authentication still applies; no cookies or arbitrary web origins.
        app.add_middleware(
            CORSMiddleware,
            allow_origin_regex=r"http://127\.0\.0\.1:[0-9]{1,5}",
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "If-Match"],
        )
    static_dir = Path(__file__).resolve().parents[1] / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/healthz", include_in_schema=False)
    def liveness(response: Response):
        """Process liveness only; never disclose data or claim dependency readiness."""
        response.headers["Cache-Control"] = "no-store"
        return {"status": "ok"}

    @app.get("/auth/client-config", include_in_schema=False)
    def auth_client_config(response: Response):
        """Expose only browser-safe Auth settings when the API requires a session."""
        response.headers["Cache-Control"] = "no-store"
        publishable_key = getattr(settings, "supabase_auth_publishable_key", None)
        auth_url = getattr(settings, "supabase_auth_url", None)
        configured = bool(
            auth_verifier is not None
            and isinstance(auth_url, str)
            and auth_url.startswith("https://")
            and isinstance(publishable_key, str)
            and publishable_key.startswith("sb_publishable_")
        )
        return {
            "required": auth_verifier is not None,
            "configured": configured,
            "url": auth_url if configured else None,
            "publishable_key": publishable_key if configured else None,
        }

    @app.get("/documents", include_in_schema=False)
    @app.get("/documents/", include_in_schema=False)
    def documents_page():
        page = static_dir / "documents" / "index.html"
        if not page.is_file():
            raise HTTPException(status_code=503, detail="A interface documental ainda não foi compilada")
        return FileResponse(page, media_type="text/html")

    @app.get("/api/settings")
    def get_settings():
        require_local_runtime("Configurações de integrações")
        return settings_management_service.payload()

    @app.put("/api/settings")
    def update_settings(request: SettingsUpdate):
        require_local_runtime("Configurações de integrações")
        nonlocal settings
        try:
            settings = settings_management_service.update(
                request.values or {},
                request.secrets or {},
            )
        except UnallowedSetting as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Configuração não permitida: {exc}",
            ) from exc
        except UnallowedSecret as exc:
            raise HTTPException(status_code=400, detail=f"Segredo não permitido: {exc}") from exc
        if settings_management_service.supports_overrides:
            configure_integrations()
        return settings_management_service.payload()

    @app.get("/api/accounts")
    def accounts(request: Request):
        if finance_service_factory is not None:
            return {
                "items": finance_service_factory.accounts(
                    get_authenticated_principal(request)
                )
            }
        return {"items": store.list_accounts()}

    @app.post("/api/backup")
    def create_database_backup():
        require_local_runtime("Backup SQLite")
        try:
            backup_path = store.create_backup()
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Não foi possível criar o backup local: {exc}",
            ) from exc
        return {
            "status": "created",
            "file_name": backup_path.name,
            "path": str(backup_path),
            "size_bytes": backup_path.stat().st_size,
        }

    @app.put("/api/accounts/{account_id}/alias")
    def account_alias(
        account_id: str,
        request: AccountAliasRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.account_alias_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.account_alias_service if local_finance else None
        try:
            return service.update(account_id, request.alias)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/settings/test")
    async def test_connections(request: ConnectionTestRequest):
        require_local_runtime("Teste de integrações")
        try:
            return await settings_connection_test_service.test(
                request.service,
                google=sheets_client,
                pluggy=pluggy_connector,
            )
        except InvalidConnectionSelection as exc:
            raise HTTPException(
                status_code=400,
                detail="Serviço de conexão inválido",
            ) from exc

    @app.post("/api/settings/google/reauthorize")
    def reauthorize_google():
        require_local_runtime("Reautorização do Google Sheets")
        try:
            return google_sheets_reauthorization_service.reauthorize(sheets_client)
        except GoogleSheetsNotConfigured as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except GoogleSheetsReauthorizationFailed as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/import/google-sheet-history")
    def import_google_sheet_history(
        request: HistoryImportRequest,
        http_request: Request,
    ):
        if sheets_client is None:
            raise HTTPException(
                status_code=503,
                detail="Google Sheets ainda não está configurado. Defina GOOGLE_SHEETS_ID.",
        )
        worksheet = request.worksheet or getattr(settings, "historical_worksheet", "Listas de itens")
        year = request.year or getattr(settings, "historical_year", 2026)
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_history_import_service(
                get_authenticated_principal(http_request),
                sheets_client,
            )
        else:
            service = GoogleSheetHistoryImportService(store, sheets_client)
        try:
            imported = service.import_history(worksheet=worksheet, year=year)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        parsed = imported.parsed
        return {
            "status": "imported",
            "worksheet": worksheet,
            "year": year,
            "summary": {**parsed.as_dict()["summary"], **imported.persistence},
            "issues": [issue.as_dict() for issue in parsed.issues],
        }

    @app.post("/api/reconciliation/spreadsheet")
    async def reconcile_spreadsheet(
        http_request: Request,
        file: UploadFile = File(...),
        worksheet: str = Query(default="Listas de itens"),
        year: int = Query(default=2026, ge=2000, le=2100),
    ):
        filename = Path(file.filename or "").name
        if not filename.lower().endswith(".xlsx"):
            raise HTTPException(status_code=422, detail="Envie uma planilha no formato XLSX")
        content = await file.read()
        if not content:
            raise HTTPException(status_code=422, detail=f"{filename or 'A planilha'} está vazia")
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_reconciliation_service(
                get_authenticated_principal(http_request),
                parse_xlsx,
            )
        else:
            service = HistoricalSheetReconciliationService(store, parse_xlsx)
        try:
            result = service.reconcile_upload(
                content=content,
                filename=filename,
                worksheet=worksheet,
                year=year,
            )
        except HistoryWorkbookError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Não foi possível interpretar {exc.filename}: {exc}",
            ) from exc
        return {
            "status": "reconciled",
            "filename": filename,
            "worksheet": worksheet,
            "year": year,
            **result,
        }

    @app.get("/api/historical-entries")
    def historical_entries(
        request: Request,
        source_document_id: str | None = Query(default=None),
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.historical_entries_service(
                get_authenticated_principal(request)
            )
        else:
            service = HistoricalEntriesService(store)
        return {"items": service.list(source_document_id)}

    @app.middleware("http")
    async def disable_ui_cache(request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(static_dir / "index.html")

    @app.get("/api/health")
    def health(request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_health_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.transaction_health_service if local_finance else None
        metrics = service.summarize()
        return {
            "status": "ok",
            "transactions": metrics.transaction_count,
            "pending": metrics.pending_count,
            "exportable": metrics.exportable_count,
            "pluggy_configured": pluggy_was_injected or bool(
                api_configured
                or (
                    finance_service_factory is None
                    and (settings.meu_pluggy_email or keychain.get(settings.meu_pluggy_user_key))
                    and settings.playwright_user_data_dir.exists()
                )
            ),
            "pluggy_mode": pluggy_mode,
            "pluggy_fallback_configured": browser_fallback is not None,
            "sheets_configured": sheets_client is not None,
        }

    @app.get("/api/transactions")
    def transactions(
        request: Request,
        start: date | None = Query(default=None),
        end: date | None = Query(default=None),
        include_suggestions: bool = Query(default=True),
    ):
        if finance_service_factory is not None:
            listing_service = finance_service_factory.transaction_listing(
                get_authenticated_principal(request)
            )
        else:
            listing_service = local_finance.transaction_listing_service if local_finance else None
        if listing_service is None:
            raise HTTPException(status_code=503, detail="Consulta financeira indisponível")

        items = []
        for entry in listing_service.list_transactions(
            start,
            end,
            include_suggestions=include_suggestions,
        ):
            item = entry.transaction
            serialized = _serialize(
                item,
                account_alias=(
                    entry.account_alias if entry.account_exists else _NO_ALIAS_OVERRIDE
                ),
            )
            serialized["smart_suggestions"] = entry.smart_suggestions
            items.append(serialized)
        return {"items": items}

    @app.get("/api/transactions/{transaction_id}")
    def transaction_detail(transaction_id: str, request: Request):
        if finance_service_factory is not None:
            detail_service = finance_service_factory.transaction_detail(
                get_authenticated_principal(request)
            )
        else:
            detail_service = local_finance.transaction_detail_service if local_finance else None
        try:
            detail = detail_service.get(transaction_id)
        except TransactionDetailNotFound as exc:
            raise HTTPException(status_code=404, detail="Transação não encontrada") from exc
        item = detail.transaction
        transaction_payload = _serialize(
            item,
            account_alias=detail.account.get("alias") if detail.account else _NO_ALIAS_OVERRIDE,
        )
        transaction_payload["raw"] = item.raw
        transaction_payload["tags"] = detail.tags
        return {
            "transaction": transaction_payload,
            "account": detail.account,
            "suggestions": detail.suggestions,
            "related": {
                "parent": _serialize(detail.parent) if detail.parent else None,
                "children": [_serialize(child) for child in detail.children],
            },
        }

    @app.put("/api/transactions/{transaction_id}/tags")
    def update_transaction_tags(
        transaction_id: str,
        request: TagsRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_tag_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_tag_service if local_finance else None
        try:
            tags = service.replace(transaction_id, request.tags)
        except TransactionTagsNotFound as exc:
            raise HTTPException(status_code=404, detail="Transação não encontrada") from exc
        except TransactionTagsValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"tags": tags}

    @app.get("/api/analysis")
    def analysis(
        request: Request,
        start: date | None = Query(default=None),
        end: date | None = Query(default=None),
        compare_start: date | None = Query(default=None),
        compare_end: date | None = Query(default=None),
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_analysis_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.transaction_analysis_service if local_finance else None
        try:
            return service.analyze(
                start=start,
                end=end,
                compare_start=compare_start,
                compare_end=compare_end,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/categories")
    def categories():
        return {"categories": category_catalog}

    @app.get("/api/classification-rules")
    def classification_rules(request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.classification_rule_management_service if local_finance else None
        return {
            "items": [rule.__dict__ for rule in service.list()]
        }

    @app.post("/api/classification-rules")
    def create_classification_rule(request: RuleRequest, http_request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.classification_rule_management_service if local_finance else None
        name = request.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Informe o nome da regra")
        conditions = rule_conditions_from_request(request)
        try:
            change = service.create(
                name=name,
                conditions=conditions,
                expense_category=request.expense_category,
                transaction_category=request.transaction_category,
                transaction_subcategory=request.transaction_subcategory,
            )
        except (InvalidClassificationPath, InvalidClassificationRule) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "rule": change.rule.__dict__,
            "affected": change.affected,
            "created": change.created,
        }

    @app.put("/api/classification-rules/{rule_id}")
    def update_classification_rule(
        rule_id: str,
        request: RuleRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.classification_rule_management_service if local_finance else None
        previous = service.get(rule_id)
        if previous is None:
            raise HTTPException(status_code=404, detail="Regra não encontrada")
        name = request.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Informe o nome da regra")
        conditions = rule_conditions_from_request(request)
        try:
            change = service.update(
                previous,
                name=name,
                conditions=conditions,
                expense_category=request.expense_category,
                transaction_category=request.transaction_category,
                transaction_subcategory=request.transaction_subcategory,
            )
        except (InvalidClassificationPath, InvalidClassificationRule) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"rule": change.rule.__dict__, "affected": change.affected, "updated": True}

    @app.delete("/api/classification-rules/{rule_id}")
    def delete_classification_rule(rule_id: str, request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.classification_rule_management_service if local_finance else None
        try:
            affected = service.delete(rule_id)
        except ClassificationRuleNotFound as exc:
            raise HTTPException(status_code=404, detail="Regra não encontrada") from exc
        return {"status": "deleted", "affected": affected}

    @app.get("/api/exclusion-rules")
    def exclusion_rules(request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.exclusion_rule_management_service if local_finance else None
        return {
            "items": [rule.__dict__ for rule in service.list()],
            "system_items": [
                {
                    "id": "system-self-transfer",
                    "name": "Autotransferências e pagamentos de fatura",
                    "description": "Transferências entre suas contas e quitações de fatura são ignoradas automaticamente.",
                }
            ],
        }

    def exclusion_rule_payload(
        request: ExclusionRuleRequest,
    ) -> tuple[str, tuple[RuleCondition, ...]]:
        name = request.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Informe o nome da regra")
        conditions = tuple(
            RuleCondition(str(item.get("match_type", "")), str(item.get("pattern", "")).strip())
            for item in request.conditions
            if str(item.get("match_type", "")) in MATCH_TYPES and str(item.get("pattern", "")).strip()
        )
        if not conditions:
            raise HTTPException(status_code=400, detail="Adicione ao menos uma condição válida")
        return name, conditions

    @app.post("/api/exclusion-rules")
    def create_exclusion_rule(request: ExclusionRuleRequest, http_request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.exclusion_rule_management_service if local_finance else None
        name, conditions = exclusion_rule_payload(request)
        try:
            change = service.create(name=name, conditions=conditions)
        except InvalidExclusionRule as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"rule": change.rule.__dict__, "affected": change.affected}

    @app.put("/api/exclusion-rules/{rule_id}")
    def update_exclusion_rule(
        rule_id: str,
        request: ExclusionRuleRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.exclusion_rule_management_service if local_finance else None
        previous = service.get(rule_id)
        if previous is None:
            raise HTTPException(status_code=404, detail="Regra não encontrada")
        name, conditions = exclusion_rule_payload(request)
        try:
            change = service.update(
                previous,
                name=name,
                conditions=conditions,
            )
        except InvalidExclusionRule as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"rule": change.rule.__dict__, "affected": change.affected}

    @app.delete("/api/exclusion-rules/{rule_id}")
    def delete_exclusion_rule(rule_id: str, request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.exclusion_rule_management_service if local_finance else None
        try:
            affected = service.delete(rule_id)
        except ExclusionRuleNotFound as exc:
            raise HTTPException(status_code=404, detail="Regra não encontrada") from exc
        return {"status": "deleted", "affected": affected}

    @app.get("/api/manual-templates")
    def manual_templates(http_request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.manual_template_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.manual_template_service if local_finance else None
        return {"items": [_serialize_template(item) for item in service.list()]}

    @app.post("/api/manual-templates")
    def create_manual_template(
        request: ManualTemplateRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.manual_template_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.manual_template_service if local_finance else None
        try:
            template = service.create(
                name=request.name,
                occurred_on=request.date,
                description=request.description,
                direction=request.direction,
                account_id=request.account_id,
                category=request.category,
            )
        except ManualTemplateValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize_template(template)

    @app.delete("/api/manual-templates/{template_id}")
    def delete_manual_template(template_id: str, http_request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.manual_template_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.manual_template_service if local_finance else None
        if not service.delete(template_id):
            raise HTTPException(status_code=404, detail="Template não encontrado")
        return {"status": "deleted"}

    @app.post("/api/transactions/manual")
    def create_manual_transaction(
        request: ManualTransactionRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.manual_transaction_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.manual_transaction_service if local_finance else None
        try:
            transaction = service.create(
                occurred_on=request.date,
                description=request.description,
                amount=request.amount,
                direction=request.direction,
                account_id=request.account_id,
                category=request.category,
            )
        except ManualTransactionValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize(transaction)

    @app.post("/api/sync")
    async def sync(http_request: Request):
        if pluggy_connector is None:
            return {"status": "not_configured", "message": "Nenhuma fonte Pluggy está configurada"}
        service = TransactionSyncService(
            store,
            local_finance.transaction_rule_application_service if local_finance else None,
        )
        mode = pluggy_mode or "injected"
        if finance_service_factory is not None:
            if pluggy_mode == "browser":
                raise HTTPException(
                    status_code=503,
                    detail="A sincronização autenticada requer a API oficial Pluggy.",
                )
            service = finance_service_factory.transaction_sync_service(
                get_authenticated_principal(http_request)
            )
            mode = "api"
            fallback = None
        else:
            fallback = browser_fallback
        try:
            summary = await service.sync(
                pluggy_connector,
                mode=mode,
                fallback=fallback,
            )
            return {
                "status": summary.status,
                "count": summary.count,
                "message": summary.message,
                "source": summary.source,
            }
        except InteractiveAuthenticationRequired as exc:
            raise HTTPException(status_code=428, detail=str(exc)) from exc
        except Exception as exc:
            if runtime_mode == "hosted":
                raise HTTPException(status_code=502, detail="Falha na sincronização Pluggy; tente novamente.") from None
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/import/bradesco")
    def import_bradesco(password: str | None = Form(default=None)):
        require_local_runtime("Importação de PDFs da pasta local docs-local")
        pdfs = sorted(Path("docs-local").glob("*.pdf"))
        if not pdfs:
            return {"status": "not_found", "count": 0, "message": "Nenhum PDF do Bradesco foi encontrado em docs-local"}
        try:
            summary = local_finance.bradesco_import_service.import_files(
                [BradescoImportFile(pdf.name, path=pdf) for pdf in pdfs],
                password=password,
            )
        except BradescoImportDocumentError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Falha ao ler {exc.filename}: {exc}",
            ) from exc
        return {
            "status": "imported",
            "count": summary.count,
            "files": summary.files,
            **summary.persistence,
        }

    @app.post("/api/import/bradesco/files")
    async def import_bradesco_files(
        request: Request,
        files: list[UploadFile] = File(...),
        password: str | None = Form(default=None),
    ):
        if not files:
            raise HTTPException(status_code=400, detail="Envie pelo menos um PDF")
        import_files: list[BradescoImportFile] = []
        for upload in files:
            filename = Path(upload.filename or "").name
            if not filename.lower().endswith(".pdf"):
                raise HTTPException(status_code=422, detail=f"{filename or 'Arquivo'} não é um PDF")
            content = await upload.read()
            if not content:
                raise HTTPException(status_code=422, detail=f"{filename} está vazio")
            document_id = f"bradesco-upload:{hashlib.sha256(content).hexdigest()}"
            import_files.append(
                BradescoImportFile(
                    filename,
                    content=content,
                    document_id=document_id,
                )
            )
        if finance_service_factory is not None:
            service = finance_service_factory.bradesco_import_service(
                get_authenticated_principal(request),
                bradesco_parser,
            )
        else:
            service = local_finance.bradesco_import_service if local_finance else None
        try:
            summary = service.import_files(
                import_files,
                password=password,
            )
        except BradescoImportDocumentError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Falha ao ler {exc.filename}: {exc}",
            ) from exc
        return {
            "status": "imported",
            "count": summary.count,
            "files": summary.files,
            **summary.persistence,
        }

    @app.post("/api/import/csv/files")
    async def import_csv_files(
        request: Request,
        files: list[UploadFile] = File(...),
    ):
        if not files:
            raise HTTPException(status_code=400, detail="Envie pelo menos um CSV")
        import_files: list[CSVImportFile] = []
        for upload in files:
            filename = Path(upload.filename or "").name
            if not filename.lower().endswith(".csv"):
                raise HTTPException(status_code=422, detail=f"{filename or 'Arquivo'} não é um CSV")
            content = await upload.read()
            if not content:
                raise HTTPException(status_code=422, detail=f"{filename} está vazio")
            import_files.append(CSVImportFile(filename, content))
        if finance_service_factory is not None:
            service = finance_service_factory.csv_import_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.csv_import_service if local_finance else None
        try:
            summary = service.import_files(import_files)
        except CSVImportDocumentError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Falha ao ler {exc.filename}: {exc}",
            ) from exc
        return {
            "status": "imported",
            "count": summary.count,
            "files": summary.files,
            "issues": summary.issues,
        }

    @app.post("/api/transactions/{transaction_id}/category")
    def update_category(
        transaction_id: str,
        request: CategoryUpdate,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_classification_stage_service if local_finance else None
        try:
            updated = service.set_legacy_category(
                transaction_id,
                request.category,
            )
        except TransactionNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail="Transação não encontrada",
            ) from exc
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/classification")
    def classify_transaction(
        transaction_id: str,
        request: ClassificationRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_classification_service if local_finance else None
        try:
            updated = service.classify(
                transaction_id,
                request.expense_category,
                request.transaction_category,
                request.transaction_subcategory,
            )
        except TransactionNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail="Transação não encontrada",
            ) from exc
        except InvalidClassificationPath as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize(updated)

    @app.post("/api/transactions/classification/batch")
    def classify_transactions_batch(
        request: BatchClassificationRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_classification_service if local_finance else None
        try:
            updated_items = service.classify_many(
                request.transaction_ids,
                request.expense_category,
                request.transaction_category,
                request.transaction_subcategory,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except TransactionsNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail=f"Transações não encontradas: {', '.join(exc.transaction_ids)}",
            ) from exc
        return {"count": len(updated_items), "items": [_serialize(item) for item in updated_items]}

    @app.post("/api/transactions/{transaction_id}/classification/transaction-category")
    def classify_transaction_category(
        transaction_id: str,
        request: ClassificationStageRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_classification_stage_service if local_finance else None
        try:
            updated = service.set_transaction_category(
                transaction_id,
                request.value,
            )
        except TransactionNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail="Transação não encontrada",
            ) from exc
        except InvalidClassificationPath as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/classification/expense-category")
    def classify_expense_category(
        transaction_id: str,
        request: ClassificationStageRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_classification_stage_service if local_finance else None
        try:
            updated = service.set_expense_category(
                transaction_id,
                request.value,
            )
        except TransactionNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail="Transação não encontrada",
            ) from exc
        except InvalidClassificationPath as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/classification/subcategory")
    def classify_transaction_subcategory(
        transaction_id: str,
        request: ClassificationStageRequest,
        http_request: Request,
    ):
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_classification_stage_service if local_finance else None
        try:
            updated = service.set_subcategory(
                transaction_id,
                request.value,
            )
        except TransactionNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail="Transação não encontrada",
            ) from exc
        except InvalidClassificationPath as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/exclude")
    def exclude(transaction_id: str, request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.lifecycle_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.transaction_lifecycle_service if local_finance else None
        try:
            updated = service.exclude(transaction_id)
        except TransactionLifecycleNotFound as exc:
            raise HTTPException(status_code=404, detail="Transação não encontrada") from exc
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/restore")
    def restore(transaction_id: str, request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.lifecycle_service(
                get_authenticated_principal(request)
            )
        else:
            service = local_finance.transaction_lifecycle_service if local_finance else None
        try:
            updated = service.restore(transaction_id)
        except TransactionLifecycleNotFound as exc:
            raise HTTPException(status_code=404, detail="Transação não encontrada") from exc
        return _serialize(updated)

    @app.post("/api/transactions/join")
    def join(request: JoinRequest, http_request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_composition_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_composition_service if local_finance else None
        try:
            consolidated, _children = service.join(
                request.transaction_ids,
                description=request.description,
                category=request.category,
                reporting_amount=request.reporting_amount,
                reporting_currency=request.reporting_currency,
            )
        except TransactionCompositionNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail="Uma ou mais transações não foram encontradas",
            ) from exc
        except TransactionCompositionValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"transaction": _serialize(consolidated)}

    @app.post("/api/transactions/{transaction_id}/split")
    def split(transaction_id: str, request: SplitRequest, http_request: Request):
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_composition_service(
                get_authenticated_principal(http_request)
            )
        else:
            service = local_finance.transaction_composition_service if local_finance else None
        parts = tuple(
            SplitPart(
                description=str(part.get("description") or ""),
                amount=str(part.get("amount") or "0"),
                category=part.get("category"),
            )
            for part in request.parts
        )
        try:
            updated, children = service.split(transaction_id, parts)
        except TransactionCompositionNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail="Transação não encontrada",
            ) from exc
        except TransactionCompositionValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"items": [_serialize(updated), *[_serialize(child) for child in children]]}

    @app.post("/api/export/preview")
    def export_preview(request: ExportRequest, http_request: Request):
        if sheets_client is None:
            raise HTTPException(
                status_code=503,
                detail="Google Sheets ainda não está configurado. Defina GOOGLE_SHEETS_ID.",
        )
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_export_service(
                get_authenticated_principal(http_request),
                sheets_client,
            )
        else:
            service = TransactionSheetExportService(store, sheets_client)
        try:
            summary = service.preview(request.transaction_ids)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "preview", **summary}

    @app.post("/api/export")
    def export(request: ExportRequest, http_request: Request):
        if sheets_client is None:
            raise HTTPException(
                status_code=503,
                detail="Google Sheets ainda não está configurado. Defina GOOGLE_SHEETS_ID.",
        )
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_export_service(
                get_authenticated_principal(http_request),
                sheets_client,
            )
        else:
            service = TransactionSheetExportService(store, sheets_client)
        try:
            summary = service.export(request.transaction_ids)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "exported", **summary}

    if finance_service_factory is not None:
        from financial_interpreter.api.documents import mount_scoped_documents

        mount_scoped_documents(
            app, get_authenticated_principal,
            document_target_service_factory=document_target_service_factory,
            document_group_service_factory=document_group_service_factory,
            document_read_service_factory=document_read_service_factory,
            document_intake_service_factory=document_intake_service_factory,
            document_classification_service_factory=document_classification_service_factory,
            drive_move_plan_service_factory=drive_move_plan_service_factory,
        )
    else:
        from financial_interpreter.bootstrap.local_documents import (
            mount_local_documents,
        )

        mount_local_documents(
            app, settings=settings, base_settings=base_settings, store=store,
            keychain=keychain, document_service=document_service,
            drive_test_service=drive_test_service,
            local_runtime_guard=local_documents_runtime_guard,
            initialize_schema=initialize_local_documents,
        )

    return app


app = _LazyASGIApp(create_app)
