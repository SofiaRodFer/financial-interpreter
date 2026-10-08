import hashlib
import threading
from dataclasses import is_dataclass, replace
from datetime import date
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .bradesco import BradescoPDFParser
from .category_catalog import load_category_catalog
from .classification_rules import (
    MATCH_TYPES,
    RuleCondition,
)
from .config import Settings
from .connectors.google_sheets import GoogleSheetsClient, GoogleSheetsConfig
from .connectors.meu_pluggy import (
    InteractiveAuthenticationRequired,
    MeuPluggyBrowserConnector,
    MeuPluggyConfig,
)
from .connectors.meu_pluggy_collector import MeuPluggyPageCollector
from .connectors.pluggy_api import PluggyApiConfig, PluggyApiConnector
from .domain import (
    SplitPart,
    Transaction,
)
from .manual_templates import ManualTemplate
from .modules.authentication import (
    AccessTokenVerifier,
    APIAuthenticationMiddleware,
    AuthenticatedPrincipal,
)
from .modules.documents.classification_service_factory import (
    DocumentClassificationServiceFactory,
)
from .modules.documents.drive_move_service_factory import DriveMovePlanServiceFactory
from .modules.documents.group_service_factory import DocumentGroupServiceFactory
from .modules.documents.intake_service_factory import DocumentIntakeServiceFactory
from .modules.documents.read_service_factory import DocumentReadServiceFactory
from .modules.documents.service_factory import DocumentTargetServiceFactory
from .modules.finance.account_alias import AccountAliasService
from .modules.finance.bradesco_import import (
    BradescoImportDocumentError,
    BradescoImportFile,
    BradescoImportService,
)
from .modules.finance.category_path import resolve_manual_category_path
from .modules.finance.classification import (
    InvalidClassificationPath,
    TransactionClassificationService,
    TransactionClassificationStageService,
    TransactionNotFound,
    TransactionsNotFound,
)
from .modules.finance.csv_import import (
    CSVImportDocumentError,
    CSVImportFile,
    TransactionCSVImportService,
)
from .modules.finance.exclusion_rule_management import (
    ExclusionRuleManagementService,
    ExclusionRuleNotFound,
    InvalidExclusionRule,
)
from .modules.finance.historical_entries import HistoricalEntriesService
from .modules.finance.legacy_classification_repair import (
    LegacyManualClassificationRepairService,
)
from .modules.finance.manual_template_management import (
    ManualTemplateManagementService,
    ManualTemplateValidationError,
)
from .modules.finance.manual_transaction import (
    ManualTransactionService,
    ManualTransactionValidationError,
)
from .modules.finance.rule_application import TransactionRuleApplicationService
from .modules.finance.rule_management import (
    ClassificationRuleManagementService,
    ClassificationRuleNotFound,
    InvalidClassificationRule,
)
from .modules.finance.rule_reapplication import TransactionRuleReapplicationService
from .modules.finance.service_factory import FinanceServiceFactory
from .modules.finance.sheet_export import TransactionSheetExportService
from .modules.finance.sheet_history_import import GoogleSheetHistoryImportService
from .modules.finance.sheet_reconciliation import (
    HistoricalSheetReconciliationService,
    HistoryWorkbookError,
)
from .modules.finance.transaction_analysis import TransactionAnalysisService
from .modules.finance.transaction_composition import (
    TransactionCompositionNotFound,
    TransactionCompositionService,
    TransactionCompositionValidationError,
)
from .modules.finance.transaction_detail import (
    TransactionDetailNotFound,
    TransactionDetailService,
)
from .modules.finance.transaction_health import TransactionHealthService
from .modules.finance.transaction_lifecycle import (
    TransactionLifecycleNotFound,
    TransactionLifecycleService,
)
from .modules.finance.transaction_listing import TransactionListingService
from .modules.finance.transaction_sync import TransactionSyncService
from .modules.finance.transaction_tags import (
    TransactionTagService,
    TransactionTagsNotFound,
    TransactionTagsValidationError,
)
from .modules.settings_connections import (
    InvalidConnectionSelection,
    SettingsConnectionTestService,
)
from .modules.settings_management import (
    SettingsManagementService,
    UnallowedSecret,
    UnallowedSetting,
)
from .modules.sheets_reauthorization import (
    GoogleSheetsNotConfigured,
    GoogleSheetsReauthorizationFailed,
    GoogleSheetsReauthorizationService,
)
from .secrets import MacOSKeychain, SecretStore
from .sheet_history import parse_xlsx
from .storage import TransactionStore

_NO_ALIAS_OVERRIDE = object()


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


def _sheet_sync_status(transaction: Transaction, account_alias: object = _NO_ALIAS_OVERRIDE) -> str:
    if not transaction.exported_at or not transaction.export_hash:
        return "not_exported"

    raw = dict(transaction.raw)
    if account_alias is not _NO_ALIAS_OVERRIDE:
        if account_alias:
            raw["_account_alias"] = str(account_alias)
        else:
            raw.pop("_account_alias", None)
    current_hash = GoogleSheetsClient.export_hash(replace(transaction, raw=raw))
    return "synced" if current_hash == transaction.export_hash else "needs_update"


def _serialize(
    transaction: Transaction,
    *,
    account_alias: object = _NO_ALIAS_OVERRIDE,
) -> dict[str, Any]:
    return {
        "id": transaction.id,
        "source": transaction.source,
        "account_id": transaction.account_id,
        "date": transaction.occurred_on.isoformat(),
        "description": transaction.description,
        "amount": str(transaction.amount),
        "currency": transaction.currency,
        "original_amount": str(transaction.original_amount) if transaction.original_amount is not None else None,
        "original_currency": transaction.original_currency,
        "source_category": transaction.source_category,
        "category": transaction.category,
        "expense_category": transaction.expense_category,
        "transaction_category": transaction.transaction_category,
        "transaction_subcategory": transaction.transaction_subcategory,
        "classification_origin": transaction.classification_origin,
        "kind": transaction.kind,
        "status": transaction.status,
        "excluded": transaction.excluded,
        "parent_id": transaction.parent_id,
        "superseded_by": transaction.superseded_by,
        "occurred_at": transaction.occurred_at,
        "source_created_at": transaction.source_created_at,
        "source_updated_at": transaction.source_updated_at,
        "source_category_id": transaction.source_category_id,
        "provider_code": transaction.provider_code,
        "provider_id": transaction.provider_id,
        "operation_type": transaction.operation_type,
        "operation_type_additional_info": transaction.operation_type_additional_info,
        "payment_method": transaction.payment_method,
        "payer_name": transaction.payer_name,
        "receiver_name": transaction.receiver_name,
        "merchant_name": transaction.merchant_name,
        "merchant_business_name": transaction.merchant_business_name,
        "merchant_cnpj": transaction.merchant_cnpj,
        "merchant_category": transaction.merchant_category,
        "installment_number": transaction.installment_number,
        "total_installments": transaction.total_installments,
        "total_amount": (
            str(transaction.total_amount) if transaction.total_amount is not None else None
        ),
        "purchase_date": transaction.purchase_date,
        "exported_at": transaction.exported_at,
        "export_hash": transaction.export_hash,
        "source_deleted_at": transaction.source_deleted_at,
        "source_deletion_event_id": transaction.source_deletion_event_id,
        "exportable": transaction.exportable,
        "sheet_sync_status": _sheet_sync_status(transaction, account_alias),
    }


def _serialize_template(template: ManualTemplate) -> dict[str, Any]:
    return {
        "id": template.id,
        "name": template.name,
        "date": template.occurred_on.isoformat(),
        "description": template.description,
        "direction": template.direction,
        "account_id": template.account_id,
        "category": template.category,
        "enabled": template.enabled,
    }


def create_app(
    *,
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
        from pydantic import BaseModel
    except ImportError as exc:  # pragma: no cover - exercised only without project deps
        raise RuntimeError(
            "A UI requer as dependências do projeto. Execute pip install -e '.[dev]'"
        ) from exc

    class CategoryUpdate(BaseModel):
        category: str | None = None

    class JoinRequest(BaseModel):
        transaction_ids: list[str]
        description: str
        category: str | None = None
        reporting_amount: str | None = None
        reporting_currency: str | None = None

    class SplitRequest(BaseModel):
        parts: list[dict[str, str | None]]

    class TagsRequest(BaseModel):
        tags: list[str]

    class ExportRequest(BaseModel):
        transaction_ids: list[str] = []

    class HistoryImportRequest(BaseModel):
        worksheet: str | None = None
        year: int | None = None

    class SettingsUpdate(BaseModel):
        values: dict[str, str | None] | None = None
        secrets: dict[str, str | None] | None = None

    class ConnectionTestRequest(BaseModel):
        service: str = "all"

    class AccountAliasRequest(BaseModel):
        alias: str | None = None

    class ManualTransactionRequest(BaseModel):
        date: date
        description: str
        amount: str
        direction: str = "debit"
        account_id: str = "manual"
        category: str | None = None

    class ManualTemplateRequest(BaseModel):
        name: str
        date: date
        description: str
        direction: str = "debit"
        account_id: str = "manual"
        category: str | None = None

    class ClassificationRequest(BaseModel):
        expense_category: str
        transaction_category: str
        transaction_subcategory: str

    class BatchClassificationRequest(ClassificationRequest):
        transaction_ids: list[str]

    class ClassificationStageRequest(BaseModel):
        value: str

    class ExclusionRuleRequest(BaseModel):
        name: str
        conditions: list[dict[str, str]] = []

    class RuleConditionRequest(BaseModel):
        match_type: str
        pattern: str

    class RuleRequest(BaseModel):
        name: str
        match_type: str | None = None
        pattern: str | None = None
        conditions: list[RuleConditionRequest] = []
        expense_category: str
        transaction_category: str
        transaction_subcategory: str

    base_settings = Settings.from_env()
    runtime_mode = getattr(base_settings, "runtime_mode", "local")
    if runtime_mode == "hosted":
        raise RuntimeError(
            "Hosted runtime is not ready: request-scoped PostgreSQL composition and backup/restore are required"
        )
    if runtime_mode != "local":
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

    store = store or TransactionStore(base_settings.database_path)
    if finance_service_factory is None and transaction_listing_service is None:
        transaction_listing_service = TransactionListingService(store, category_catalog)
    transaction_classification_service = TransactionClassificationService(
        store,
        category_catalog,
    )
    transaction_classification_stage_service = TransactionClassificationStageService(
        store,
        category_catalog,
    )
    transaction_rule_application_service = TransactionRuleApplicationService(store)
    csv_import_service = TransactionCSVImportService(
        store,
        transaction_rule_application_service,
    )
    bradesco_parser = BradescoPDFParser()
    bradesco_import_service = BradescoImportService(
        store,
        transaction_rule_application_service,
        bradesco_parser,
    )
    transaction_rule_reapplication_service = TransactionRuleReapplicationService(
        store,
        transaction_rule_application_service,
    )
    classification_rule_management_service = ClassificationRuleManagementService(
        store,
        category_catalog,
        transaction_rule_reapplication_service,
    )
    exclusion_rule_management_service = ExclusionRuleManagementService(
        store,
        transaction_rule_reapplication_service,
    )
    transaction_lifecycle_service = TransactionLifecycleService(store)
    transaction_composition_service = TransactionCompositionService(store)
    transaction_tag_service = TransactionTagService(store)
    transaction_detail_service = TransactionDetailService(
        store,
        category_catalog,
        transaction_tag_service,
    )
    transaction_analysis_service = TransactionAnalysisService(store)
    transaction_health_service = TransactionHealthService(store)
    store.exclude_system_autotransfers()
    store.exclude_system_card_bill_payments()
    keychain = secret_store if secret_store is not None else MacOSKeychain()
    settings_management_service = SettingsManagementService(store, keychain, base_settings)
    settings_connection_test_service = SettingsConnectionTestService()
    google_sheets_reauthorization_service = GoogleSheetsReauthorizationService()
    account_alias_service = AccountAliasService(store)
    settings = settings_management_service.effective_settings

    from .infrastructure import build_document_infrastructure
    from .modules.documents.repository import DocumentRepository
    from .modules.documents.service import DocumentService

    configured_documents_database = (
        getattr(settings, "documents_database_path", None) or store.path
    )
    if is_dataclass(settings):
        document_settings = replace(
            settings,
            database_path=store.path,
            documents_database_path=configured_documents_database,
        )
    else:
        # Compatibilidade com Settings simples injetados por integrações antigas.
        document_settings = SimpleNamespace(
            database_path=store.path,
            documents_database_path=configured_documents_database,
            documents_root=getattr(settings, "documents_root", None),
        )
    document_infrastructure = build_document_infrastructure(document_settings)
    if document_service is None:
        document_service = DocumentService(
            DocumentRepository(document_infrastructure.database),
            document_infrastructure.blobs,
        )

    def secret_value(field_name: str) -> str | None:
        return settings_management_service.secret_value(field_name)

    manual_category_path = partial(
        resolve_manual_category_path,
        category_catalog,
    )

    manual_transaction_service = ManualTransactionService(
        store,
        transaction_rule_application_service,
        manual_category_path,
    )
    manual_template_service = ManualTemplateManagementService(store)

    LegacyManualClassificationRepairService(store, manual_category_path).repair()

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
    pluggy_mode = "injected" if pluggy_was_injected else None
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

    configure_integrations()

    app = FastAPI(title="Interpretador Financeiro", version="0.1.0")
    if auth_verifier is not None:
        app.add_middleware(APIAuthenticationMiddleware, verifier=auth_verifier)
    static_dir = Path(__file__).with_name("static")
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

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
        service = account_alias_service
        if finance_service_factory is not None:
            service = finance_service_factory.account_alias_service(
                get_authenticated_principal(http_request)
            )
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
        service = GoogleSheetHistoryImportService(store, sheets_client)
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_history_import_service(
                get_authenticated_principal(http_request),
                sheets_client,
            )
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
        service = HistoricalSheetReconciliationService(store, parse_xlsx)
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_reconciliation_service(
                get_authenticated_principal(http_request),
                parse_xlsx,
            )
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
        service = HistoricalEntriesService(store)
        if finance_service_factory is not None:
            service = finance_service_factory.historical_entries_service(
                get_authenticated_principal(request)
            )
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
        service = transaction_health_service
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_health_service(
                get_authenticated_principal(request)
            )
        metrics = service.summarize()
        return {
            "status": "ok",
            "transactions": metrics.transaction_count,
            "pending": metrics.pending_count,
            "exportable": metrics.exportable_count,
            "pluggy_configured": pluggy_was_injected or bool(
                api_configured
                or (
                    (settings.meu_pluggy_email or keychain.get(settings.meu_pluggy_user_key))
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
        listing_service = transaction_listing_service
        if finance_service_factory is not None:
            listing_service = finance_service_factory.transaction_listing(
                get_authenticated_principal(request)
            )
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
        detail_service = transaction_detail_service
        if finance_service_factory is not None:
            detail_service = finance_service_factory.transaction_detail(
                get_authenticated_principal(request)
            )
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
        service = transaction_tag_service
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_tag_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_analysis_service
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_analysis_service(
                get_authenticated_principal(request)
            )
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
        service = classification_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(request)
            )
        return {
            "items": [rule.__dict__ for rule in service.list()]
        }

    @app.post("/api/classification-rules")
    def create_classification_rule(request: RuleRequest, http_request: Request):
        service = classification_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(http_request)
            )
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
        service = classification_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(http_request)
            )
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
        service = classification_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_rule_management_service(
                get_authenticated_principal(request)
            )
        try:
            affected = service.delete(rule_id)
        except ClassificationRuleNotFound as exc:
            raise HTTPException(status_code=404, detail="Regra não encontrada") from exc
        return {"status": "deleted", "affected": affected}

    @app.get("/api/exclusion-rules")
    def exclusion_rules(request: Request):
        service = exclusion_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(request)
            )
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
        service = exclusion_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(http_request)
            )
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
        service = exclusion_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(http_request)
            )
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
        service = exclusion_rule_management_service
        if finance_service_factory is not None:
            service = finance_service_factory.exclusion_rule_management_service(
                get_authenticated_principal(request)
            )
        try:
            affected = service.delete(rule_id)
        except ExclusionRuleNotFound as exc:
            raise HTTPException(status_code=404, detail="Regra não encontrada") from exc
        return {"status": "deleted", "affected": affected}

    @app.get("/api/manual-templates")
    def manual_templates(http_request: Request):
        service = manual_template_service
        if finance_service_factory is not None:
            service = finance_service_factory.manual_template_service(
                get_authenticated_principal(http_request)
            )
        return {"items": [_serialize_template(item) for item in service.list()]}

    @app.post("/api/manual-templates")
    def create_manual_template(
        request: ManualTemplateRequest,
        http_request: Request,
    ):
        service = manual_template_service
        if finance_service_factory is not None:
            service = finance_service_factory.manual_template_service(
                get_authenticated_principal(http_request)
            )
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
        service = manual_template_service
        if finance_service_factory is not None:
            service = finance_service_factory.manual_template_service(
                get_authenticated_principal(http_request)
            )
        if not service.delete(template_id):
            raise HTTPException(status_code=404, detail="Template não encontrado")
        return {"status": "deleted"}

    @app.post("/api/transactions/manual")
    def create_manual_transaction(
        request: ManualTransactionRequest,
        http_request: Request,
    ):
        service = manual_transaction_service
        if finance_service_factory is not None:
            service = finance_service_factory.manual_transaction_service(
                get_authenticated_principal(http_request)
            )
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
            transaction_rule_application_service,
        )
        mode = pluggy_mode or "injected"
        fallback = browser_fallback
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
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/import/bradesco")
    def import_bradesco(password: str | None = Form(default=None)):
        require_local_runtime("Importação de PDFs da pasta local docs-local")
        pdfs = sorted(Path("docs-local").glob("*.pdf"))
        if not pdfs:
            return {"status": "not_found", "count": 0, "message": "Nenhum PDF do Bradesco foi encontrado em docs-local"}
        try:
            summary = bradesco_import_service.import_files(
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
        service = bradesco_import_service
        if finance_service_factory is not None:
            service = finance_service_factory.bradesco_import_service(
                get_authenticated_principal(request),
                bradesco_parser,
            )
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
        service = csv_import_service
        if finance_service_factory is not None:
            service = finance_service_factory.csv_import_service(
                get_authenticated_principal(request)
            )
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
        service = transaction_classification_stage_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_classification_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_classification_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_classification_stage_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_classification_stage_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_classification_stage_service
        if finance_service_factory is not None:
            service = finance_service_factory.classification_stage_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_lifecycle_service
        if finance_service_factory is not None:
            service = finance_service_factory.lifecycle_service(
                get_authenticated_principal(request)
            )
        try:
            updated = service.exclude(transaction_id)
        except TransactionLifecycleNotFound as exc:
            raise HTTPException(status_code=404, detail="Transação não encontrada") from exc
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/restore")
    def restore(transaction_id: str, request: Request):
        service = transaction_lifecycle_service
        if finance_service_factory is not None:
            service = finance_service_factory.lifecycle_service(
                get_authenticated_principal(request)
            )
        try:
            updated = service.restore(transaction_id)
        except TransactionLifecycleNotFound as exc:
            raise HTTPException(status_code=404, detail="Transação não encontrada") from exc
        return _serialize(updated)

    @app.post("/api/transactions/join")
    def join(request: JoinRequest, http_request: Request):
        service = transaction_composition_service
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_composition_service(
                get_authenticated_principal(http_request)
            )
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
        service = transaction_composition_service
        if finance_service_factory is not None:
            service = finance_service_factory.transaction_composition_service(
                get_authenticated_principal(http_request)
            )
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
        service = TransactionSheetExportService(store, sheets_client)
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_export_service(
                get_authenticated_principal(http_request),
                sheets_client,
            )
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
        service = TransactionSheetExportService(store, sheets_client)
        if finance_service_factory is not None:
            service = finance_service_factory.sheet_export_service(
                get_authenticated_principal(http_request),
                sheets_client,
            )
        try:
            summary = service.export(request.transaction_ids)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "exported", **summary}

    from .modules.documents.drive_routes import create_drive_test_router
    from .modules.documents.drive_test_service import DriveTestService
    from .modules.documents.routes import create_documents_router
    from .modules.documents.rule_draft_routes import (
        create_document_rule_drafts_router,
    )
    from .modules.documents.rules_routes import create_rules_router
    from .modules.documents.rules_service import RuleService
    from .modules.documents.target_routes import create_document_targets_router
    documents_database = document_infrastructure.database
    document_rules = RuleService(documents_database, document_service)
    if drive_test_service is None:
        drive_test_service = DriveTestService(
            documents_database,
            keychain,
            lambda: getattr(
                settings,
                "google_drive_test_client_file",
                base_settings.google_drive_test_client_file,
            ),
            expected_email=lambda: getattr(settings, "google_account_email", None),
        )

    # Montar por último preserva a ordem de introspecção das rotas antigas;
    # versões recentes do FastAPI mantêm APIRouter como um item composto.
    if document_target_service_factory is not None:
        app.include_router(
            create_document_targets_router(
                document_target_service_factory,
                get_authenticated_principal,
            )
        )
        app.include_router(
            create_document_rule_drafts_router(
                document_target_service_factory,
                get_authenticated_principal,
            )
        )
    if document_group_service_factory is not None:
        from .modules.documents.group_routes import create_document_group_router

        app.include_router(
            create_document_group_router(
                document_group_service_factory,
                get_authenticated_principal,
            )
        )
    if document_read_service_factory is not None:
        from .modules.documents.read_routes import create_document_read_router

        app.include_router(
            create_document_read_router(
                document_read_service_factory,
                get_authenticated_principal,
                classification_enabled=(
                    document_classification_service_factory is not None
                ),
                grouping_enabled=document_group_service_factory is not None,
                uploads_enabled=document_intake_service_factory is not None,
                drive_move_enabled=drive_move_plan_service_factory is not None,
            )
        )
    if document_intake_service_factory is not None:
        from .modules.documents.intake_routes import create_document_intake_router

        app.include_router(
            create_document_intake_router(
                document_intake_service_factory,
                get_authenticated_principal,
            )
        )
    if document_classification_service_factory is not None:
        from .modules.documents.classification_routes import (
            create_document_classification_router,
        )

        app.include_router(
            create_document_classification_router(
                document_classification_service_factory,
                get_authenticated_principal,
            )
        )
    if drive_move_plan_service_factory is not None:
        from .modules.documents.drive_move_routes import (
            create_drive_move_plan_router,
        )

        app.include_router(
            create_drive_move_plan_router(
                drive_move_plan_service_factory,
                get_authenticated_principal,
            )
        )
    app.include_router(
        create_rules_router(
            document_rules,
            local_runtime_guard=local_documents_runtime_guard,
        )
    )
    app.include_router(
        create_documents_router(
            document_service,
            document_rules,
            local_runtime_guard=local_documents_runtime_guard,
        )
    )
    app.include_router(
        create_drive_test_router(
            drive_test_service,
            local_runtime_guard=local_documents_runtime_guard,
        )
    )

    return app


app = _LazyASGIApp(create_app)
