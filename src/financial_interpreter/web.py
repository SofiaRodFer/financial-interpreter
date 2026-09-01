import hashlib
from tempfile import NamedTemporaryFile
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from .classification_rules import (
    MATCH_TYPES,
    ClassificationRule,
    apply_classification_rules,
)
from .config import Settings
from .bradesco import BradescoPDFParser
from .category_catalog import load_category_catalog
from .connectors.google_sheets import GoogleSheetsClient, GoogleSheetsConfig
from .connectors.meu_pluggy_collector import MeuPluggyPageCollector
from .connectors.meu_pluggy import (
    InteractiveAuthenticationRequired,
    MeuPluggyBrowserConnector,
    MeuPluggyConfig,
)
from .connectors.pluggy_api import PluggyApiConfig, PluggyApiConnector
from .domain import SplitPart, Transaction, join_transactions, split_transaction
from .manual_templates import ManualTemplate
from .normalization import normalize_transaction
from .secrets import MacOSKeychain
from .storage import TransactionStore


def _serialize(transaction: Transaction) -> dict[str, Any]:
    return {
        "id": transaction.id,
        "source": transaction.source,
        "account_id": transaction.account_id,
        "date": transaction.occurred_on.isoformat(),
        "description": transaction.description,
        "amount": str(transaction.amount),
        "currency": transaction.currency,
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
        "exportable": transaction.exportable,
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
):
    try:
        from fastapi import FastAPI, File, HTTPException, Query, UploadFile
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

    class SplitRequest(BaseModel):
        parts: list[dict[str, str | None]]

    class ExportRequest(BaseModel):
        transaction_ids: list[str] = []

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

    class ClassificationStageRequest(BaseModel):
        value: str

    class RuleRequest(BaseModel):
        name: str
        match_type: str
        pattern: str
        expense_category: str
        transaction_category: str
        transaction_subcategory: str

    settings = Settings.from_env()
    category_catalog = load_category_catalog()
    store = store or TransactionStore(settings.database_path)

    def classification_path_is_valid(
        expense_category: str,
        transaction_category: str,
        transaction_subcategory: str,
    ) -> bool:
        subcategories = category_catalog.get(expense_category, {}).get(transaction_category)
        return subcategories is not None and transaction_subcategory in subcategories

    def expenses_for(transaction_category: str) -> list[str]:
        return [
            expense
            for expense, groups in category_catalog.items()
            if transaction_category in groups
        ]

    def apply_rules(transactions: list[Transaction]) -> list[Transaction]:
        rules = store.list_rules()
        return [apply_classification_rules(transaction, rules) for transaction in transactions]

    def reapply_rules_to_existing() -> int:
        rules = store.list_rules()
        changed = 0
        for transaction in store.list():
            if transaction.classification_origin in {"manual", "system"}:
                continue
            updated = apply_classification_rules(transaction, rules)
            if updated != transaction:
                store.upsert(updated)
                changed += 1
        return changed
    keychain = MacOSKeychain()
    pluggy_was_injected = pluggy_connector is not None
    pluggy_mode = "injected" if pluggy_was_injected else None
    api_configured = bool(
        settings.pluggy_client_id
        and settings.pluggy_client_secret
        and settings.pluggy_item_ids
    )
    browser_fallback = None
    if (
        pluggy_connector is None
        and settings.playwright_user_data_dir
        and settings.playwright_user_data_dir.exists()
    ):
        browser_fallback = MeuPluggyBrowserConnector(
            keychain,
            MeuPluggyConfig(
                overview_url=settings.meu_pluggy_url,
                login_method=settings.meu_pluggy_login_method,
                user_data_dir=settings.playwright_user_data_dir,
                headless=settings.playwright_headless,
                user_key=settings.meu_pluggy_user_key,
                email=settings.meu_pluggy_email,
                password_key=settings.meu_pluggy_password_key,
                password=settings.meu_pluggy_password,
            ),
            collector=MeuPluggyPageCollector(),
        )
    if pluggy_connector is None and api_configured:
        pluggy_connector = PluggyApiConnector(
            PluggyApiConfig(
                api_url=settings.pluggy_api_url,
                client_id=settings.pluggy_client_id,
                client_secret=settings.pluggy_client_secret,
                item_ids=settings.pluggy_item_ids,
            )
        )
        pluggy_mode = "api"
    elif pluggy_connector is None and browser_fallback is not None:
        pluggy_connector = browser_fallback
        browser_fallback = None
        pluggy_mode = "browser"
    if sheets_client is None and settings.google_sheets_id:
        sheets_client = GoogleSheetsClient(
            keychain,
            GoogleSheetsConfig(
                spreadsheet_id=settings.google_sheets_id,
                credentials_file=settings.google_credentials_file,
                worksheet=settings.google_worksheet,
            ),
        )

    app = FastAPI(title="Interpretador Financeiro", version="0.1.0")
    static_dir = Path(__file__).with_name("static")
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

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
    ):
        return {"items": [_serialize(item) for item in store.list(start, end)]}

    @app.get("/api/categories")
    def categories():
        return {"categories": category_catalog}

    @app.get("/api/classification-rules")
    def classification_rules():
        return {"items": [rule.__dict__ for rule in store.list_rules()]}

    @app.post("/api/classification-rules")
    def create_classification_rule(request: RuleRequest):
        name = request.name.strip()
        pattern = request.pattern.strip()
        if not name or not pattern:
            raise HTTPException(status_code=400, detail="Informe o nome e o texto da regra")
        if request.match_type not in MATCH_TYPES:
            raise HTTPException(status_code=400, detail="Tipo de correspondência inválido")
        if not classification_path_is_valid(
            request.expense_category,
            request.transaction_category,
            request.transaction_subcategory,
        ):
            raise HTTPException(status_code=400, detail="Classificação fora do catálogo")
        rule = ClassificationRule.create(
            name=name,
            match_type=request.match_type,
            pattern=pattern,
            expense_category=request.expense_category,
            transaction_category=request.transaction_category,
            transaction_subcategory=request.transaction_subcategory,
        )
        store.save_rule(rule)
        affected = reapply_rules_to_existing()
        return {"rule": rule.__dict__, "affected": affected}

    @app.delete("/api/classification-rules/{rule_id}")
    def delete_classification_rule(rule_id: str):
        if not store.delete_rule(rule_id):
            raise HTTPException(status_code=404, detail="Regra não encontrada")
        affected = reapply_rules_to_existing()
        return {"status": "deleted", "affected": affected}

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
        if request.category and request.category.strip():
            transaction = replace(
                transaction,
                source_category=None,
                category=request.category.strip(),
                classification_origin="manual",
            )
        transaction = apply_rules([transaction])[0]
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
                    raise primary_error
                try:
                    result = await browser_fallback.sync()
                    active_mode = "browser"
                    fallback_message = " API oficial indisponível; dados obtidos pelo Meu Pluggy de fallback."
                except Exception as fallback_error:
                    raise fallback_error from primary_error
            normalized = apply_rules([
                normalize_transaction(
                    raw,
                    source=str(raw.get("source") or "meu_pluggy"),
                    account_id=str(raw.get("account_id") or "unknown"),
                )
                for raw in result.records
            ])
            if active_mode == "api":
                store.upsert_many_reconciled(normalized, legacy_sources=("meu_pluggy",))
            else:
                store.upsert_many_fallback(normalized, primary_sources=("pluggy_api",))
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
    def import_bradesco():
        pdfs = sorted(Path("docs-local").glob("*.pdf"))
        if not pdfs:
            return {"status": "not_found", "count": 0, "message": "Nenhum PDF do Bradesco foi encontrado em docs-local"}
        parser = BradescoPDFParser()
        normalized: list[Transaction] = []
        for pdf in pdfs:
            try:
                raw_records = parser.parse(pdf)
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Falha ao ler {pdf.name}: {exc}") from exc
            normalized.extend(
                normalize_transaction(record, source="bradesco_pdf", account_id="bradesco-card")
                for record in raw_records
            )
        store.upsert_many(apply_rules(normalized))
        return {"status": "imported", "count": len(normalized), "files": [pdf.name for pdf in pdfs]}

    @app.post("/api/import/bradesco/files")
    async def import_bradesco_files(files: list[UploadFile] = File(...)):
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
        store.upsert_many(apply_rules(normalized))
        return {"status": "imported", "count": len(normalized), "files": imported_files}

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
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        if not classification_path_is_valid(
            request.expense_category,
            request.transaction_category,
            request.transaction_subcategory,
        ):
            raise HTTPException(status_code=400, detail="Classificação fora do catálogo")
        updated = replace(
            item,
            category=request.transaction_subcategory,
            expense_category=request.expense_category,
            transaction_category=request.transaction_category,
            transaction_subcategory=request.transaction_subcategory,
            classification_origin="manual",
        )
        store.upsert(updated, preserve_local=False)
        return _serialize(updated)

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
        store.upsert(updated)
        return _serialize(updated)

    @app.post("/api/transactions/{transaction_id}/restore")
    def restore(transaction_id: str):
        item = store.get(transaction_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Transação não encontrada")
        updated = replace(item, excluded=False, status="pending")
        store.upsert(updated)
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

    @app.post("/api/export")
    def export(request: ExportRequest):
        if sheets_client is None:
            raise HTTPException(
                status_code=503,
                detail="Google Sheets ainda não está configurado. Defina GOOGLE_SHEETS_ID.",
            )
        items = store.list()
        if request.transaction_ids:
            selected = set(request.transaction_ids)
            items = [item for item in items if item.id in selected]
        exportable = [item for item in items if item.exportable]
        try:
            summary = sheets_client.sync_transactions(exportable)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        for item in exportable:
            store.upsert(replace(item, status="exported"))
        return {"status": "exported", **summary}

    return app


app = create_app()
