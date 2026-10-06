import hashlib
import json
import threading
from dataclasses import is_dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from typing import Any

from .analysis import analyze_periods
from .bradesco import BradescoPDFParser
from .category_catalog import load_category_catalog
from .category_suggestions import suggest_categories
from .classification_rules import (
    MATCH_TYPES,
    ClassificationRule,
    ExclusionRule,
    RuleCondition,
    apply_classification_rules,
    apply_exclusion_rules,
)
from .config import SECRET_SETTING_KEYS, Settings
from .connectors.google_sheets import GoogleSheetsClient, GoogleSheetsConfig
from .connectors.meu_pluggy import (
    InteractiveAuthenticationRequired,
    MeuPluggyBrowserConnector,
    MeuPluggyConfig,
)
from .connectors.meu_pluggy_collector import MeuPluggyPageCollector
from .connectors.pluggy_api import PluggyApiConfig, PluggyApiConnector
from .csv_import import parse_csv
from .domain import (
    SplitPart,
    Transaction,
    join_transactions,
    normalize_description,
    split_transaction,
)
from .manual_templates import ManualTemplate
from .modules.finance.classification import (
    InvalidClassificationPath,
    TransactionClassificationService,
    TransactionNotFound,
    TransactionsNotFound,
)
from .modules.finance.transaction_listing import TransactionListingService
from .normalization import normalize_transaction
from .secrets import MacOSKeychain, SecretStore
from .sheet_history import parse_xlsx
from .sheet_reconciliation import reconcile_history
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
):
    try:
        from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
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
    category_catalog = load_category_catalog()
    store = store or TransactionStore(base_settings.database_path)
    if transaction_listing_service is None:
        transaction_listing_service = TransactionListingService(store, category_catalog)
    transaction_classification_service = TransactionClassificationService(
        store,
        category_catalog,
    )
    store.exclude_system_autotransfers()
    store.exclude_system_card_bill_payments()
    keychain = secret_store if secret_store is not None else MacOSKeychain()
    stored_settings = store.list_settings()
    non_secret_overrides = {
        key: item["value"]
        for key, item in stored_settings.items()
        if not item["is_secret"] and item["value"] is not None
    }
    if hasattr(base_settings, "with_overrides"):
        settings = base_settings.with_overrides(non_secret_overrides)
    else:  # Compatibilidade com objetos usados por integrações antigas.
        settings = base_settings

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
        key = SECRET_SETTING_KEYS.get(field_name)
        stored = keychain.get(key) if key else None
        return stored or getattr(settings, field_name, None)

    def classification_path_is_valid(
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> bool:
        subcategories = category_catalog.get(expense_category, {}).get(transaction_category)
        return subcategories is not None and transaction_subcategory in subcategories

    def manual_category_path(value: str | None) -> tuple[str, str, str] | None:
        """Lê o caminho completo atual e os valores legados de templates."""
        if not value or not value.strip():
            return None
        raw_value = value.strip()
        try:
            decoded = json.loads(raw_value)
        except json.JSONDecodeError:
            decoded = None
        if (
            isinstance(decoded, list)
            and len(decoded) == 3
            and all(isinstance(part, str) for part in decoded)
            and classification_path_is_valid(*decoded)
        ):
            return tuple(decoded)
        normalized_value = normalize_description(raw_value)
        for expense, groups in category_catalog.items():
            for transaction_category, subcategories in groups.items():
                for subcategory in subcategories:
                    if normalize_description(subcategory) == normalized_value:
                        return expense, transaction_category, subcategory
        return None

    def repair_legacy_manual_classifications() -> int:
        """Completa lançamentos criados quando templates salvavam só a folha."""
        changed = 0
        for item in store.list(include_replaced=True):
            if (
                item.source != "manual"
                or not item.category
                or (item.expense_category and item.transaction_category and item.transaction_subcategory)
            ):
                continue
            path = manual_category_path(item.category)
            if path is None:
                continue
            store.upsert(
                replace(
                    item,
                    category=path[2],
                    expense_category=path[0],
                    transaction_category=path[1],
                    transaction_subcategory=path[2],
                    classification_origin="manual",
                ),
                preserve_local=False,
            )
            changed += 1
        return changed

    repair_legacy_manual_classifications()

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

    def expenses_for(transaction_category: str) -> list[str]:
        return [
            expense
            for expense, groups in category_catalog.items()
            if transaction_category in groups
        ]

    def apply_rules(transactions: list[Transaction]) -> list[Transaction]:
        classification_rules = store.list_rules()
        exclusion_rules = store.list_exclusion_rules()
        applied: list[Transaction] = []
        for transaction in transactions:
            excluded = apply_exclusion_rules(transaction, exclusion_rules)
            applied.append(
                excluded
                if excluded.classification_origin == "exclusion_rule"
                else apply_classification_rules(excluded, classification_rules)
            )
        return applied

    def persist_transaction_accounts(transactions: list[Transaction]) -> None:
        known = {item["account_id"] for item in store.list_accounts()}
        for transaction in transactions:
            if transaction.account_id in known:
                continue
            store.save_account(
                {
                    "account_id": transaction.account_id,
                    "source": transaction.source,
                    "api_name": transaction.account_id,
                    "currency": transaction.currency,
                }
            )
            known.add(transaction.account_id)

    def reapply_rules_to_existing() -> int:
        changed = 0
        for transaction in store.list():
            if transaction.classification_origin in {"manual", "system"}:
                continue
            updated = apply_rules([transaction])[0]
            if updated != transaction:
                store.upsert(updated)
                changed += 1
        return changed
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
    static_dir = Path(__file__).with_name("static")
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/documents", include_in_schema=False)
    @app.get("/documents/", include_in_schema=False)
    def documents_page():
        page = static_dir / "documents" / "index.html"
        if not page.is_file():
            raise HTTPException(status_code=503, detail="A interface documental ainda não foi compilada")
        return FileResponse(page, media_type="text/html")

    setting_fields = (
        "google_sheets_id",
        "google_credentials_file",
        "google_drive_test_client_file",
        "google_worksheet",
        "historical_worksheet",
        "historical_year",
        "pluggy_api_url",
        "pluggy_client_id",
        "pluggy_item_ids",
        "meu_pluggy_url",
        "meu_pluggy_login_method",
        "playwright_user_data_dir",
        "playwright_headless",
    )

    def setting_value(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, tuple):
            return ",".join(str(item) for item in value)
        return str(value)

    def settings_payload() -> dict[str, Any]:
        current_stored = store.list_settings()
        default_settings = Settings()
        items: list[dict[str, Any]] = []
        for key in (*setting_fields, *SECRET_SETTING_KEYS):
            secret_key = SECRET_SETTING_KEYS.get(key)
            override_configured = bool(
                secret_key and keychain.get(secret_key)
            ) or key in current_stored
            if secret_key:
                env_value = getattr(base_settings, key, None)
                configured_value = secret_value(key)
                items.append(
                    {
                        "key": key,
                        "value": None,
                        "masked_value": "••••••••" if configured_value else None,
                        "secret": True,
                        "configured": bool(configured_value),
                        "source": "override" if secret_key and keychain.get(secret_key) else (
                            "env" if env_value else "default"
                        ),
                        "env_configured": bool(env_value),
                        "override_configured": override_configured,
                    }
                )
                continue
            configured_value = getattr(settings, key, getattr(default_settings, key, None))
            env_value = getattr(base_settings, key, getattr(default_settings, key, None))
            items.append(
                {
                    "key": key,
                    "value": setting_value(configured_value),
                    "secret": False,
                    "configured": configured_value is not None and configured_value != "",
                    "source": "override" if key in current_stored else (
                        "env" if configured_value != getattr(default_settings, key, None) else "default"
                    ),
                    "env_configured": env_value is not None and env_value != "",
                    "override_configured": key in current_stored,
                }
            )
        return {"items": items}

    @app.get("/api/settings")
    def get_settings():
        return settings_payload()

    @app.put("/api/settings")
    def update_settings(request: SettingsUpdate):
        nonlocal settings
        for key, value in (request.values or {}).items():
            if key not in setting_fields:
                raise HTTPException(status_code=400, detail=f"Configuração não permitida: {key}")
            store.set_setting(key, value.strip() if isinstance(value, str) and value.strip() else None)
        for key, value in (request.secrets or {}).items():
            secret_key = SECRET_SETTING_KEYS.get(key)
            if not secret_key:
                raise HTTPException(status_code=400, detail=f"Segredo não permitido: {key}")
            if value and value.strip():
                keychain.set(secret_key, value.strip())
                store.set_setting(key, "[keychain]", is_secret=True)
            else:
                keychain.delete(secret_key)
                store.set_setting(key, None)
        if hasattr(base_settings, "with_overrides"):
            settings = base_settings.with_overrides(
                {
                    key: item["value"]
                    for key, item in store.list_settings().items()
                    if not item["is_secret"] and item["value"] is not None
                }
            )
            configure_integrations()
        return settings_payload()

    @app.get("/api/accounts")
    def accounts():
        return {"items": store.list_accounts()}

    @app.post("/api/backup")
    def create_database_backup():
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
    def account_alias(account_id: str, request: AccountAliasRequest):
        try:
            store.set_account_alias(account_id, request.alias)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        account = next(
            (item for item in store.list_accounts() if item["account_id"] == account_id),
            None,
        )
        return account or {"account_id": account_id, "alias": request.alias}

    @app.post("/api/settings/test")
    async def test_connections(request: ConnectionTestRequest):
        if request.service not in {"all", "google", "pluggy"}:
            raise HTTPException(status_code=400, detail="Serviço de conexão inválido")
        results: list[dict[str, Any]] = []
        if request.service in {"all", "google"}:
            if sheets_client is None:
                results.append({"service": "google", "status": "not_configured", "message": "Google Sheets não configurado"})
            else:
                try:
                    metadata = sheets_client.test_connection()
                    results.append({
                        "service": "google",
                        "status": "ok",
                        "message": f"Planilha acessível: {metadata.get('properties', {}).get('title', 'sem título')}",
                    })
                except Exception as exc:
                    results.append({"service": "google", "status": "error", "message": str(exc)})
        if request.service in {"all", "pluggy"}:
            if pluggy_connector is None:
                results.append({"service": "pluggy", "status": "not_configured", "message": "Pluggy não configurado"})
            elif hasattr(pluggy_connector, "test_connection"):
                try:
                    result = await pluggy_connector.test_connection()
                    results.append({"service": "pluggy", **result})
                except Exception as exc:
                    results.append({"service": "pluggy", "status": "error", "message": str(exc)})
            else:
                results.append({"service": "pluggy", "status": "ok", "message": "Fonte Pluggy configurada"})
        return {
            "status": "ok" if all(item["status"] != "error" for item in results) else "error",
            "items": results,
        }

    @app.post("/api/settings/google/reauthorize")
    def reauthorize_google():
        if sheets_client is None:
            raise HTTPException(status_code=503, detail="Google Sheets ainda não está configurado")
        try:
            sheets_client.reauthorize()
            metadata = sheets_client.test_connection()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "reauthorized", "spreadsheet": metadata.get("properties", {}).get("title")}

    @app.post("/api/import/google-sheet-history")
    def import_google_sheet_history(request: HistoryImportRequest):
        if sheets_client is None:
            raise HTTPException(
                status_code=503,
                detail="Google Sheets ainda não está configurado. Defina GOOGLE_SHEETS_ID.",
            )
        worksheet = request.worksheet or getattr(settings, "historical_worksheet", "Listas de itens")
        year = request.year or getattr(settings, "historical_year", 2026)
        try:
            result = sheets_client.read_history(worksheet=worksheet, year=year)
            persistence = store.sync_historical_entries(result.entries)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "status": "imported",
            "worksheet": worksheet,
            "year": year,
            "summary": {**result.as_dict()["summary"], **persistence},
            "issues": [issue.as_dict() for issue in result.issues],
        }

    @app.post("/api/reconciliation/spreadsheet")
    async def reconcile_spreadsheet(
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
        document_id = f"reconciliation-upload:{hashlib.sha256(content).hexdigest()}"
        with NamedTemporaryFile(suffix=".xlsx") as temporary:
            temporary.write(content)
            temporary.flush()
            try:
                history = parse_xlsx(
                    temporary.name,
                    sheet_name=worksheet,
                    year=year,
                    source_document_id=document_id,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"Não foi possível interpretar {filename}: {exc}",
                ) from exc
        result = reconcile_history(history, store.list())
        return {
            "status": "reconciled",
            "filename": filename,
            "worksheet": worksheet,
            "year": year,
            **result,
        }

    @app.get("/api/historical-entries")
    def historical_entries(source_document_id: str | None = Query(default=None)):
        return {"items": store.list_historical_entries(source_document_id)}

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
    def health():
        transactions = store.list()
        return {
            "status": "ok",
            "transactions": len(transactions),
            "pending": sum(item.status == "pending" for item in transactions),
            "exportable": sum(item.exportable for item in transactions),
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
        start: date | None = Query(default=None),
        end: date | None = Query(default=None),
        include_suggestions: bool = Query(default=True),
    ):
        account_aliases = {
            account["account_id"]: account.get("alias")
            for account in store.list_accounts()
        }
        items = []
        for entry in transaction_listing_service.list_transactions(
            start,
            end,
            include_suggestions=include_suggestions,
        ):
            item = entry.transaction
            serialized = _serialize(
                item,
                account_alias=account_aliases.get(item.account_id, _NO_ALIAS_OVERRIDE),
            )
            serialized["smart_suggestions"] = entry.smart_suggestions
            items.append(serialized)
        return {"items": items}

    @app.get("/api/transactions/{transaction_id}")
    def transaction_detail(transaction_id: str):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        all_items = store.list(include_replaced=True)
        account = next(
            (account for account in store.list_accounts() if account["account_id"] == item.account_id),
            None,
        )
        parent = store.get(item.parent_id) if item.parent_id else None
        children = [candidate for candidate in all_items if candidate.parent_id == item.id]
        transaction_payload = _serialize(
            item,
            account_alias=account.get("alias") if account else _NO_ALIAS_OVERRIDE,
        )
        transaction_payload["raw"] = item.raw
        transaction_payload["tags"] = store.list_tags(item.id)
        return {
            "transaction": transaction_payload,
            "account": account,
            "suggestions": suggest_categories(item, all_items, category_catalog),
            "related": {
                "parent": _serialize(parent) if parent else None,
                "children": [_serialize(child) for child in children],
            },
        }

    @app.put("/api/transactions/{transaction_id}/tags")
    def update_transaction_tags(transaction_id: str, request: TagsRequest):
        try:
            tags = store.set_tags(transaction_id, request.tags)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Transação não encontrada") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"tags": tags}

    @app.get("/api/analysis")
    def analysis(
        start: date | None = Query(default=None),
        end: date | None = Query(default=None),
        compare_start: date | None = Query(default=None),
        compare_end: date | None = Query(default=None),
    ):
        items = store.list()
        if not items:
            today = date.today()
            start = start or today
            end = end or start
        else:
            start = start or min(item.occurred_on for item in items)
            end = end or max(item.occurred_on for item in items)
        try:
            return analyze_periods(
                items,
                start=start,
                end=end,
                compare_start=compare_start,
                compare_end=compare_end,
                investment_snapshots=store.list_investment_snapshots(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/categories")
    def categories():
        return {"categories": category_catalog}

    @app.get("/api/classification-rules")
    def classification_rules():
        return {"items": [rule.__dict__ for rule in store.list_rules()]}

    @app.post("/api/classification-rules")
    def create_classification_rule(request: RuleRequest):
        name = request.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Informe o nome da regra")
        conditions = rule_conditions_from_request(request)
        if not classification_path_is_valid(
            request.expense_category,
            request.transaction_category,
            request.transaction_subcategory,
        ):
            raise HTTPException(status_code=400, detail="Classificação fora do catálogo")
        existing_rule = next(
            (
                item
                for item in store.list_rules()
                if item.enabled
                and item.conditions == conditions
                and item.expense_category == request.expense_category
                and item.transaction_category == request.transaction_category
                and item.transaction_subcategory == request.transaction_subcategory
            ),
            None,
        )
        if existing_rule is not None:
            affected = reapply_rules_to_existing()
            return {"rule": existing_rule.__dict__, "affected": affected, "created": False}
        rule = ClassificationRule.create(
            name=name,
            match_type=conditions[0].match_type,
            pattern=conditions[0].pattern,
            expense_category=request.expense_category,
            transaction_category=request.transaction_category,
            transaction_subcategory=request.transaction_subcategory,
            conditions=conditions,
        )
        store.save_rule(rule)
        affected = reapply_rules_to_existing()
        return {"rule": rule.__dict__, "affected": affected, "created": True}

    @app.put("/api/classification-rules/{rule_id}")
    def update_classification_rule(rule_id: str, request: RuleRequest):
        previous = next((item for item in store.list_rules() if item.id == rule_id), None)
        if previous is None:
            raise HTTPException(status_code=404, detail="Regra não encontrada")
        name = request.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Informe o nome da regra")
        conditions = rule_conditions_from_request(request)
        if not classification_path_is_valid(
            request.expense_category,
            request.transaction_category,
            request.transaction_subcategory,
        ):
            raise HTTPException(status_code=400, detail="Classificação fora do catálogo")
        rule = ClassificationRule(
            id=previous.id,
            name=name,
            match_type=conditions[0].match_type,
            pattern=conditions[0].pattern,
            expense_category=request.expense_category,
            transaction_category=request.transaction_category,
            transaction_subcategory=request.transaction_subcategory,
            enabled=previous.enabled,
            conditions=conditions,
        )
        store.save_rule(rule)
        affected = reapply_rules_to_existing()
        return {"rule": rule.__dict__, "affected": affected, "updated": True}

    @app.delete("/api/classification-rules/{rule_id}")
    def delete_classification_rule(rule_id: str):
        if not store.delete_rule(rule_id):
            raise HTTPException(status_code=404, detail="Regra não encontrada")
        affected = reapply_rules_to_existing()
        return {"status": "deleted", "affected": affected}

    @app.get("/api/exclusion-rules")
    def exclusion_rules():
        return {
            "items": [rule.__dict__ for rule in store.list_exclusion_rules()],
            "system_items": [
                {
                    "id": "system-self-transfer",
                    "name": "Autotransferências e pagamentos de fatura",
                    "description": "Transferências entre suas contas e quitações de fatura são ignoradas automaticamente.",
                }
            ],
        }

    def create_exclusion_rule_from_request(request: ExclusionRuleRequest) -> ExclusionRule:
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
        return ExclusionRule.create(
            name=name,
            match_type=conditions[0].match_type,
            pattern=conditions[0].pattern,
            conditions=conditions,
        )

    @app.post("/api/exclusion-rules")
    def create_exclusion_rule(request: ExclusionRuleRequest):
        rule = create_exclusion_rule_from_request(request)
        store.save_exclusion_rule(rule)
        return {"rule": rule.__dict__, "affected": reapply_rules_to_existing()}

    @app.put("/api/exclusion-rules/{rule_id}")
    def update_exclusion_rule(rule_id: str, request: ExclusionRuleRequest):
        previous = next((item for item in store.list_exclusion_rules() if item.id == rule_id), None)
        if previous is None:
            raise HTTPException(status_code=404, detail="Regra não encontrada")
        created = create_exclusion_rule_from_request(request)
        rule = ExclusionRule(
            id=previous.id,
            name=created.name,
            match_type=created.match_type,
            pattern=created.pattern,
            enabled=previous.enabled,
            conditions=created.conditions,
        )
        store.save_exclusion_rule(rule)
        return {"rule": rule.__dict__, "affected": reapply_rules_to_existing()}

    @app.delete("/api/exclusion-rules/{rule_id}")
    def delete_exclusion_rule(rule_id: str):
        if not store.delete_exclusion_rule(rule_id):
            raise HTTPException(status_code=404, detail="Regra não encontrada")
        return {"status": "deleted", "affected": reapply_rules_to_existing()}

    @app.get("/api/manual-templates")
    def manual_templates():
        return {"items": [_serialize_template(item) for item in store.list_manual_templates()]}

    @app.post("/api/manual-templates")
    def create_manual_template(request: ManualTemplateRequest):
        name = request.name.strip()
        description = request.description.strip()
        account_id = request.account_id.strip() or "manual"
        direction = request.direction.strip().lower()
        if not name:
            raise HTTPException(status_code=400, detail="Informe um nome para o template")
        if not description:
            raise HTTPException(status_code=400, detail="Informe uma descrição")
        if direction not in {"debit", "credit"}:
            raise HTTPException(status_code=400, detail="Tipo de lançamento inválido")
        template = ManualTemplate.create(
            name=name,
            occurred_on=request.date,
            description=description,
            direction=direction,
            account_id=account_id,
            category=request.category.strip() if request.category and request.category.strip() else None,
        )
        store.save_manual_template(template)
        return _serialize_template(template)

    @app.delete("/api/manual-templates/{template_id}")
    def delete_manual_template(template_id: str):
        if not store.delete_manual_template(template_id):
            raise HTTPException(status_code=404, detail="Template não encontrado")
        return {"status": "deleted"}

    @app.post("/api/transactions/manual")
    def create_manual_transaction(request: ManualTransactionRequest):
        description = request.description.strip()
        account_id = request.account_id.strip() or "manual"
        direction = request.direction.strip().lower()
        if not description:
            raise HTTPException(status_code=400, detail="Informe uma descrição")
        if direction not in {"debit", "credit"}:
            raise HTTPException(status_code=400, detail="Tipo de lançamento inválido")
        path = manual_category_path(request.category)
        if request.category and request.category.strip() and path is None:
            raise HTTPException(status_code=400, detail="Categoria manual inválida")
        try:
            transaction = normalize_transaction(
                {
                    "date": request.date.isoformat(),
                    "description": description,
                    "amount": request.amount,
                    "direction": direction,
                    "account_id": account_id,
                    "category": request.category.strip() if request.category and request.category.strip() else None,
                    "kind": "manual",
                },
                source="manual",
                account_id=account_id,
            )
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise HTTPException(status_code=400, detail=f"Valor inválido: {exc}") from exc
        if path:
            transaction = replace(
                transaction,
                source_category=None,
                category=path[2],
                expense_category=path[0],
                transaction_category=path[1],
                transaction_subcategory=path[2],
                classification_origin="manual",
            )
        transaction = apply_rules([transaction])[0]
        persist_transaction_accounts([transaction])
        store.upsert(transaction)
        return _serialize(transaction)

    @app.post("/api/sync")
    async def sync():
        if pluggy_connector is None:
            return {"status": "not_configured", "message": "Nenhuma fonte Pluggy está configurada"}
        active_mode = pluggy_mode
        fallback_message = ""
        try:
            try:
                result = await pluggy_connector.sync()
            except Exception as primary_error:
                if browser_fallback is None or pluggy_mode != "api":
                    raise
                try:
                    result = await browser_fallback.sync()
                    active_mode = "browser"
                    fallback_message = " API oficial indisponível; dados obtidos pelo Meu Pluggy de fallback."
                except Exception as fallback_error:
                    raise fallback_error from primary_error
            normalized = apply_rules([
                normalize_transaction(
                    raw,
                    source=str(
                        raw.get("source")
                        or ("pluggy_api" if active_mode == "api" else "meu_pluggy")
                    ),
                    account_id=str(raw.get("account_id") or "unknown"),
                )
                for raw in result.records
            ])
            persist_transaction_accounts(normalized)
            for account in getattr(result, "accounts", []):
                store.save_account(account)
            if active_mode == "api":
                store.save_investment_snapshots(
                    getattr(result, "investments", []),
                    account_investments=getattr(result, "account_investments", None),
                    account_item_ids=getattr(result, "account_item_ids", None),
                )
                # A API oficial é a única fonte canônica quando responde com
                # sucesso. Não misture registros antigos do Playwright, pois
                # eles podem ser cópias com data/descrição diferentes.
                store.delete_source("meu_pluggy")
                store.upsert_many(normalized)
            else:
                store.upsert_many_fallback(normalized, primary_sources=("pluggy_api",))
            store.exclude_system_card_bill_payments()
            return {
                "status": result.status,
                "count": len(normalized),
                "message": f"{result.message}{fallback_message}".strip(),
                "source": active_mode,
            }
        except InteractiveAuthenticationRequired as exc:
            raise HTTPException(status_code=428, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/import/bradesco")
    def import_bradesco(password: str | None = Form(default=None)):
        pdfs = sorted(Path("docs-local").glob("*.pdf"))
        if not pdfs:
            return {"status": "not_found", "count": 0, "message": "Nenhum PDF do Bradesco foi encontrado em docs-local"}
        parser = BradescoPDFParser()
        normalized: list[Transaction] = []
        for pdf in pdfs:
            try:
                raw_records = parser.parse(pdf, password=password or None)
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Falha ao ler {pdf.name}: {exc}") from exc
            normalized.extend(
                normalize_transaction(record, source="bradesco_pdf", account_id="bradesco-card")
                for record in raw_records
            )
        normalized = apply_rules(normalized)
        persist_transaction_accounts(normalized)
        summary = store.import_bradesco_transactions(normalized)
        return {"status": "imported", "count": len(normalized), "files": [pdf.name for pdf in pdfs], **summary}

    @app.post("/api/import/bradesco/files")
    async def import_bradesco_files(
        files: list[UploadFile] = File(...),
        password: str | None = Form(default=None),
    ):
        if not files:
            raise HTTPException(status_code=400, detail="Envie pelo menos um PDF")
        parser = BradescoPDFParser()
        normalized: list[Transaction] = []
        imported_files: list[str] = []
        for upload in files:
            filename = Path(upload.filename or "").name
            if not filename.lower().endswith(".pdf"):
                raise HTTPException(status_code=422, detail=f"{filename or 'Arquivo'} não é um PDF")
            content = await upload.read()
            if not content:
                raise HTTPException(status_code=422, detail=f"{filename} está vazio")
            document_id = f"bradesco-upload:{hashlib.sha256(content).hexdigest()}"
            with NamedTemporaryFile(suffix=".pdf") as temporary:
                temporary.write(content)
                temporary.flush()
                try:
                    raw_records = parser.parse(
                        temporary.name,
                        source_name=filename,
                        document_id=document_id,
                        password=password or None,
                    )
                except Exception as exc:
                    raise HTTPException(status_code=422, detail=f"Falha ao ler {filename}: {exc}") from exc
            for record in raw_records:
                record.setdefault("raw", {})["uploaded_filename"] = filename
            normalized.extend(
                normalize_transaction(record, source="bradesco_pdf", account_id="bradesco-card")
                for record in raw_records
            )
            imported_files.append(filename)
        normalized = apply_rules(normalized)
        persist_transaction_accounts(normalized)
        summary = store.import_bradesco_transactions(normalized)
        return {"status": "imported", "count": len(normalized), "files": imported_files, **summary}

    @app.post("/api/import/csv/files")
    async def import_csv_files(files: list[UploadFile] = File(...)):
        if not files:
            raise HTTPException(status_code=400, detail="Envie pelo menos um CSV")
        normalized: list[Transaction] = []
        imported_files: list[str] = []
        issues: list[dict[str, Any]] = []
        for upload in files:
            filename = Path(upload.filename or "").name
            if not filename.lower().endswith(".csv"):
                raise HTTPException(status_code=422, detail=f"{filename or 'Arquivo'} não é um CSV")
            content = await upload.read()
            if not content:
                raise HTTPException(status_code=422, detail=f"{filename} está vazio")
            with NamedTemporaryFile(suffix=".csv") as temporary:
                temporary.write(content)
                temporary.flush()
                try:
                    result = parse_csv(
                        temporary.name,
                        source_name=filename,
                        document_id=f"csv-upload:{hashlib.sha256(content).hexdigest()}",
                    )
                except Exception as exc:
                    raise HTTPException(status_code=422, detail=f"Falha ao ler {filename}: {exc}") from exc
            normalized.extend(
                normalize_transaction(record, source="csv", account_id=str(record.get("account_id") or "csv"))
                for record in result.records
            )
            issues.extend({"file": filename, **issue} for issue in result.issues)
            imported_files.append(filename)
        normalized = apply_rules(normalized)
        persist_transaction_accounts(normalized)
        store.upsert_many(normalized)
        return {"status": "imported", "count": len(normalized), "files": imported_files, "issues": issues}

    @app.post("/api/transactions/{transaction_id}/category")
    def update_category(transaction_id: str, request: CategoryUpdate):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        updated = replace(
            item,
            category=request.category,
            expense_category=None,
            transaction_category=None,
            transaction_subcategory=None,
            classification_origin="manual" if request.category else None,
        )
        store.upsert(updated, preserve_local=False)
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/classification")
    def classify_transaction(transaction_id: str, request: ClassificationRequest):
        try:
            updated = transaction_classification_service.classify(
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
    def classify_transactions_batch(request: BatchClassificationRequest):
        try:
            updated_items = transaction_classification_service.classify_many(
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
    def classify_transaction_category(transaction_id: str, request: ClassificationStageRequest):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        matching_expenses = expenses_for(request.value)
        if not matching_expenses:
            raise HTTPException(status_code=400, detail="Categoria de transação fora do catálogo")
        updated = replace(
            item,
            category=None,
            transaction_category=request.value,
            expense_category=matching_expenses[0] if len(matching_expenses) == 1 else None,
            transaction_subcategory=None,
            classification_origin="manual",
        )
        store.upsert(updated, preserve_local=False)
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/classification/expense-category")
    def classify_expense_category(transaction_id: str, request: ClassificationStageRequest):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        if not item.transaction_category or request.value not in expenses_for(item.transaction_category):
            raise HTTPException(status_code=400, detail="Categoria de despesa incompatível")
        updated = replace(
            item,
            category=None,
            expense_category=request.value,
            transaction_subcategory=None,
            classification_origin="manual",
        )
        store.upsert(updated, preserve_local=False)
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/classification/subcategory")
    def classify_transaction_subcategory(transaction_id: str, request: ClassificationStageRequest):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        if not item.expense_category or not item.transaction_category or not classification_path_is_valid(
            item.expense_category,
            item.transaction_category,
            request.value,
        ):
            raise HTTPException(status_code=400, detail="Subcategoria incompatível")
        updated = replace(
            item,
            category=request.value,
            transaction_subcategory=request.value,
            classification_origin="manual",
        )
        store.upsert(updated, preserve_local=False)
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/exclude")
    def exclude(transaction_id: str):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        updated = replace(item, excluded=True, status="excluded")
        store.upsert(updated, preserve_local=False)
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/restore")
    def restore(transaction_id: str):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        updated = replace(
            item,
            excluded=False,
            status="pending",
            classification_origin=(
                "manual"
                if item.classification_origin == "system"
                and normalize_description(item.category or "") == "AUTOTRANSFERENCIA"
                else item.classification_origin
            ),
        )
        store.upsert(updated, preserve_local=False)
        return _serialize(updated)

    @app.post("/api/transactions/join")
    def join(request: JoinRequest):
        items = [store.get(item_id) for item_id in request.transaction_ids]
        if any(item is None for item in items):
            raise HTTPException(status_code=404, detail="Uma ou mais transações não foram encontradas")
        try:
            consolidated, children = join_transactions(
                [item for item in items if item is not None],
                description=request.description,
                category=request.category,
                reporting_amount=request.reporting_amount,
                reporting_currency=request.reporting_currency,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.upsert_many([*children, consolidated])
        return {"transaction": _serialize(consolidated)}

    @app.post("/api/transactions/{transaction_id}/split")
    def split(transaction_id: str, request: SplitRequest):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        try:
            parts = tuple(
                SplitPart(
                    description=str(part.get("description") or ""),
                    amount=str(part.get("amount") or "0"),
                    category=part.get("category"),
                )
                for part in request.parts
            )
            updated, children = split_transaction(item, parts)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.upsert_many([updated, *children])
        return {"items": [_serialize(updated), *[_serialize(child) for child in children]]}

    def selected_for_export(request: ExportRequest) -> list[Transaction]:
        items = store.list(include_replaced=True)
        by_id = {item.id: item for item in items}

        requested_ids = set(request.transaction_ids or [])
        related_ids: set[str] = set()
        for transaction_id in requested_ids:
            item = by_id.get(transaction_id)
            if item is None:
                continue
            if item.parent_id:
                related_ids.add(item.parent_id)
            child_ids = item.raw.get("children", [])
            if isinstance(child_ids, list):
                related_ids.update(str(child_id) for child_id in child_ids)
            related_ids.update(
                child.id for child in items if child.parent_id == item.id
            )

        sync_ids = requested_ids | related_ids
        return [
            item
            for item in items
            if (not requested_ids or item.id in sync_ids)
        ]

    def prepare_export(request: ExportRequest) -> list[Transaction]:
        candidates = selected_for_export(request)
        account_aliases = {
            item["account_id"]: item["alias"]
            for item in store.list_accounts()
            if item.get("alias")
        }
        export_timestamp = datetime.now(UTC).isoformat()
        prepared: list[Transaction] = []
        for item in candidates:
            raw = dict(item.raw)
            account_alias = account_aliases.get(item.account_id)
            if account_alias:
                raw["_account_alias"] = account_alias
            else:
                raw.pop("_account_alias", None)
            prepared_item = replace(item, raw=raw)
            export_hash = GoogleSheetsClient.export_hash(prepared_item)
            prepared.append(
                replace(
                    prepared_item,
                    exported_at=item.exported_at if item.export_hash == export_hash else export_timestamp,
                    export_hash=export_hash,
                )
            )
        return prepared

    @app.post("/api/export/preview")
    def export_preview(request: ExportRequest):
        if sheets_client is None:
            raise HTTPException(
                status_code=503,
                detail="Google Sheets ainda não está configurado. Defina GOOGLE_SHEETS_ID.",
            )
        try:
            summary = sheets_client.preview_transactions(prepare_export(request))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "preview", **summary}

    @app.post("/api/export")
    def export(request: ExportRequest):
        if sheets_client is None:
            raise HTTPException(
                status_code=503,
                detail="Google Sheets ainda não está configurado. Defina GOOGLE_SHEETS_ID.",
            )
        prepared = prepare_export(request)
        try:
            summary = sheets_client.sync_transactions(prepared)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        changes = summary.get("changes", {})
        synced_ids = set(changes.get("inserted", []) + changes.get("updated", []) + changes.get("unchanged", []))
        for item in prepared:
            if item.id in synced_ids:
                store.upsert(item)
        return {"status": "exported", **summary}

    from .modules.documents.drive_routes import create_drive_test_router
    from .modules.documents.drive_test_service import DriveTestService
    from .modules.documents.routes import create_documents_router
    from .modules.documents.rules_routes import create_rules_router
    from .modules.documents.rules_service import RuleService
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
    app.include_router(create_rules_router(document_rules))
    app.include_router(create_documents_router(document_service, document_rules))
    app.include_router(create_drive_test_router(drive_test_service))

    return app


app = _LazyASGIApp(create_app)
