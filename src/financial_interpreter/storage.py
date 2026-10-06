from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .classification_rules import ClassificationRule, ExclusionRule, RuleCondition
from .domain import Transaction, earliest_transaction, normalize_description
from .manual_templates import ManualTemplate
from .normalization import (
    AUTO_TRANSFER_CATEGORY,
    AUTO_TRANSFER_PATH,
    is_automatic_transfer,
    is_credit_card_bill_payment,
    is_same_person_transfer,
)
from .sheet_history import HistoricalEntry


def _recover_legacy_exported_status(raw: Any) -> str:
    """Recover the transaction status from rows where older exports stored 'exported'."""
    if not isinstance(raw, dict):
        return "pending"

    nested_raw = raw.get("raw") if isinstance(raw.get("raw"), dict) else {}
    transaction = raw.get("transaction") if isinstance(raw.get("transaction"), dict) else {}
    nested_transaction = (
        nested_raw.get("transaction")
        if isinstance(nested_raw.get("transaction"), dict)
        else {}
    )
    for candidate in (
        raw.get("status"),
        transaction.get("status"),
        nested_transaction.get("status"),
    ):
        if candidate is None:
            continue
        status = str(candidate).strip().lower()
        if status and status != "exported":
            return status
    # Manual and derived transactions defaulted to pending before export status
    # was overloaded into the same column.
    return "pending"


class TransactionStore:
    def __init__(self, path: str | Path = "data/financial_interpreter.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def create_backup(self) -> Path:
        """Cria e valida um snapshot consistente do banco SQLite local."""
        backup_dir = (
            self.path.parent.parent / "backups"
            if self.path.parent.name == "data"
            else self.path.parent / "backups"
        )
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = backup_dir / f"financial_interpreter-manual-{timestamp}.sqlite3"
        try:
            source = sqlite3.connect(self.path)
            try:
                destination = sqlite3.connect(target)
                try:
                    source.backup(destination)
                    integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
                finally:
                    destination.close()
            finally:
                source.close()
            if integrity != "ok":
                raise sqlite3.DatabaseError(f"O backup não passou na verificação: {integrity}")
            target.chmod(0o600)
            return target.resolve()
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def _initialize(self) -> None:
        self._backup_before_migration()
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    occurred_on TEXT NOT NULL,
                    description TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    original_amount TEXT,
                    original_currency TEXT,
                    external_id TEXT,
                    source_key TEXT NOT NULL UNIQUE,
                    source_category TEXT,
                    category TEXT,
                    expense_category TEXT,
                    transaction_category TEXT,
                    transaction_subcategory TEXT,
                    classification_origin TEXT,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    excluded INTEGER NOT NULL DEFAULT 0,
                    parent_id TEXT,
                    superseded_by TEXT,
                    raw_json TEXT NOT NULL,
                    occurred_at TEXT,
                    source_created_at TEXT,
                    source_updated_at TEXT,
                    source_category_id TEXT,
                    provider_code TEXT,
                    provider_id TEXT,
                    operation_type TEXT,
                    operation_type_additional_info TEXT,
                    payment_method TEXT,
                    payer_name TEXT,
                    receiver_name TEXT,
                    merchant_name TEXT,
                    merchant_business_name TEXT,
                    merchant_cnpj TEXT,
                    merchant_category TEXT,
                    installment_number INTEGER,
                    total_installments INTEGER,
                    total_amount TEXT,
                    purchase_date TEXT,
                    exported_at TEXT,
                    export_hash TEXT,
                    source_deleted_at TEXT,
                    source_deletion_event_id TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(occurred_on)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS investment_snapshots (
                    investment_id TEXT NOT NULL,
                    captured_on TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL,
                    subtype TEXT,
                    institution TEXT,
                    balance TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    amount_original TEXT,
                    amount_profit TEXT,
                    amount_withdrawal TEXT,
                    due_date TEXT,
                    grace_period_date TEXT,
                    issuer TEXT,
                    rate TEXT,
                    rate_type TEXT,
                    fixed_annual_rate TEXT,
                    investment_status TEXT,
                    annual_rate TEXT,
                    last_month_rate TEXT,
                    last_twelve_months_rate TEXT,
                    updated_at TEXT,
                    raw_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (investment_id, captured_on)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_investment_snapshots_date ON investment_snapshots(captured_on)"
            )
            investment_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(investment_snapshots)").fetchall()
            }
            for column in (
                "amount_withdrawal", "due_date", "grace_period_date", "issuer", "rate",
                "rate_type", "fixed_annual_rate", "investment_status",
            ):
                if column not in investment_columns:
                    connection.execute(f"ALTER TABLE investment_snapshots ADD COLUMN {column} TEXT")
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(transactions)").fetchall()
            }
            added_columns: set[str] = set()
            for column in (
                "external_id",
                "category",
                "parent_id",
                "source_category",
                "expense_category",
                "transaction_category",
                "transaction_subcategory",
                "classification_origin",
                "superseded_by",
                "occurred_at",
                "source_created_at",
                "source_updated_at",
                "source_category_id",
                "provider_code",
                "provider_id",
                "operation_type",
                "operation_type_additional_info",
                "payment_method",
                "payer_name",
                "receiver_name",
                "merchant_name",
                "merchant_business_name",
                "merchant_cnpj",
                "merchant_category",
                "installment_number",
                "total_installments",
                "total_amount",
                "purchase_date",
                "exported_at",
                "export_hash",
                "original_amount",
                "original_currency",
                "source_deleted_at",
                "source_deletion_event_id",
            ):
                if column not in columns:
                    connection.execute(f"ALTER TABLE transactions ADD COLUMN {column} TEXT")
                    added_columns.add(column)
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_transactions_external ON transactions(source, external_id)"
            )
            if "classification_origin" in added_columns:
                connection.execute(
                    """
                    UPDATE transactions
                    SET classification_origin = 'system'
                    WHERE UPPER(COALESCE(category, '')) IN ('AUTOTRANSFERENCIA', 'AUTOTRANSFERÊNCIA')
                    """
                )
                connection.execute(
                    """
                    UPDATE transactions
                    SET classification_origin = 'manual'
                    WHERE classification_origin IS NULL
                      AND expense_category IS NOT NULL
                      AND transaction_category IS NOT NULL
                      AND transaction_subcategory IS NOT NULL
                    """
                )
                connection.execute(
                    """
                    UPDATE transactions
                    SET source_category = COALESCE(source_category, category), category = NULL
                    WHERE classification_origin IS NULL
                      AND category IS NOT NULL
                      AND source NOT IN ('manual', 'derived')
                    """
                )
                connection.execute(
                    """
                    UPDATE transactions
                    SET classification_origin = 'manual'
                    WHERE classification_origin IS NULL
                      AND category IS NOT NULL
                      AND source IN ('manual', 'derived')
                    """
                )
            for row in connection.execute(
                "SELECT id, description, category, source_category, classification_origin FROM transactions"
            ).fetchall():
                if row["classification_origin"] is not None:
                    continue
                imported_category = normalize_description(
                    row["category"] or row["source_category"] or ""
                )
                if (
                    imported_category == "AUTOTRANSFERENCIA"
                    or is_automatic_transfer(row["description"])
                ):
                    connection.execute(
                        """
                        UPDATE transactions
                        SET category = ?, expense_category = ?, transaction_category = ?,
                            transaction_subcategory = ?, classification_origin = 'system',
                            excluded = 1, status = 'excluded'
                        WHERE id = ?
                        """,
                        (AUTO_TRANSFER_CATEGORY, *AUTO_TRANSFER_PATH, row["id"]),
                    )

            # Registros antigos guardavam a compra internacional somente na
            # moeda original. A resposta crua da Pluggy também contém o valor
            # convertido para a moeda da conta; usamos esse valor nas análises
            # e preservamos o original para apresentação.
            foreign_rows = connection.execute(
                "SELECT id, amount, currency, raw_json FROM transactions "
                "WHERE original_amount IS NULL AND source = 'pluggy_api'"
            ).fetchall()
            for row in foreign_rows:
                raw = json.loads(row["raw_json"])
                raw_payload = raw.get("raw") if isinstance(raw.get("raw"), dict) else {}
                transaction = raw_payload.get("transaction") if isinstance(raw_payload.get("transaction"), dict) else {}
                account = raw_payload.get("account") if isinstance(raw_payload.get("account"), dict) else {}
                converted = transaction.get("amountInAccountCurrency")
                account_currency = account.get("currencyCode")
                if converted is None or not account_currency or str(account_currency).upper() == str(row["currency"]).upper():
                    continue
                sign = -1 if Decimal(row["amount"]) < 0 else 1
                connection.execute(
                    "UPDATE transactions SET amount = ?, currency = ?, original_amount = ?, original_currency = ? WHERE id = ?",
                    (
                        str(Decimal(str(converted)) * sign),
                        str(account_currency).upper(),
                        row["amount"],
                        row["currency"],
                        row["id"],
                    ),
                )

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS classification_rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    match_type TEXT NOT NULL,
                    pattern TEXT NOT NULL,
                    expense_category TEXT NOT NULL,
                    transaction_category TEXT NOT NULL,
                    transaction_subcategory TEXT NOT NULL,
                    conditions_json TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            rule_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(classification_rules)").fetchall()
            }
            if "conditions_json" not in rule_columns:
                connection.execute("ALTER TABLE classification_rules ADD COLUMN conditions_json TEXT")

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS exclusion_rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    match_type TEXT NOT NULL,
                    pattern TEXT NOT NULL,
                    conditions_json TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS manual_templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    occurred_on TEXT NOT NULL,
                    description TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    category TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    account_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    item_id TEXT,
                    institution TEXT,
                    type TEXT,
                    subtype TEXT,
                    number TEXT,
                    api_name TEXT,
                    marketing_name TEXT,
                    currency TEXT,
                    alias TEXT,
                    raw_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    is_secret INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS historical_entries (
                    fingerprint TEXT PRIMARY KEY,
                    source_document_id TEXT NOT NULL,
                    source_sheet_id TEXT NOT NULL,
                    source_sheet_name TEXT NOT NULL,
                    source_cell TEXT NOT NULL,
                    period TEXT NOT NULL,
                    date_precision TEXT NOT NULL,
                    expense_category TEXT NOT NULL,
                    transaction_category TEXT NOT NULL,
                    transaction_subcategory TEXT NOT NULL,
                    component_index INTEGER NOT NULL,
                    amount TEXT NOT NULL,
                    formula TEXT,
                    effective_cell_value TEXT NOT NULL,
                    parse_status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_historical_document
                ON historical_entries(source_document_id)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS transaction_tags (
                    transaction_id TEXT NOT NULL,
                    tag TEXT NOT NULL COLLATE NOCASE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (transaction_id, tag)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_transaction_tags_tag ON transaction_tags(tag)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS pluggy_webhook_events (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL CHECK (provider = 'pluggy'),
                    application_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    item_id TEXT,
                    account_id TEXT,
                    created_at_from TEXT,
                    transaction_ids_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL CHECK (status IN (
                        'pending','processing','retry','processed','ignored','dead'
                    )),
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                    available_at TEXT NOT NULL,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    received_at TEXT NOT NULL,
                    processed_at TEXT,
                    last_error TEXT,
                    UNIQUE (provider, application_id, event_id)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pluggy_webhook_events_ready
                ON pluggy_webhook_events(status, available_at, lease_expires_at)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS pluggy_webhook_attempts (
                    id TEXT PRIMARY KEY,
                    event_row_id TEXT NOT NULL
                        REFERENCES pluggy_webhook_events(id) ON DELETE RESTRICT,
                    attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
                    worker_id TEXT NOT NULL,
                    claimed_at TEXT NOT NULL,
                    finished_at TEXT,
                    outcome TEXT NOT NULL CHECK (outcome IN (
                        'running','succeeded','retry_wait','dead','lease_expired'
                    )),
                    error_code TEXT,
                    UNIQUE (event_row_id, attempt_no)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pluggy_webhook_attempts_event
                ON pluggy_webhook_attempts(event_row_id, attempt_no)
                """
            )

        self._backfill_consolidated_temporal_data()

    def _backfill_consolidated_temporal_data(self) -> int:
        """Alinha datas das junções e separações às originais, com backup."""
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM transactions").fetchall()
        by_id = {row["id"]: self._from_row(row) for row in rows}
        children: dict[str, list[Transaction]] = {}
        for item in by_id.values():
            if item.parent_id and item.status == "consolidated":
                children.setdefault(item.parent_id, []).append(item)
        fields = ("occurred_on", "occurred_at", "purchase_date", "source_created_at", "source_updated_at")
        resolved: dict[str, Transaction] = {}

        def resolve(item: Transaction, visiting: frozenset[str]) -> Transaction:
            if item.id in resolved:
                return resolved[item.id]
            if item.id in visiting:
                return item
            split_parent = item.raw.get("parent")
            if item.source == "derived" and isinstance(split_parent, str) and split_parent in by_id:
                parent = resolve(by_id[split_parent], visiting | {item.id})
                item = replace(item, **{name: getattr(parent, name) for name in fields})
            elif item.source == "derived" and item.kind == "consolidated":
                originals = children.get(item.id, [])
                if originals:
                    oldest = earliest_transaction(resolve(child, visiting | {item.id}) for child in originals)
                    item = replace(item, **{name: getattr(oldest, name) for name in fields})
            resolved[item.id] = item
            return item

        updates = []
        for item in by_id.values():
            if item.source != "derived" or (item.kind != "consolidated" and not item.raw.get("parent")):
                continue
            fixed = resolve(item, frozenset())
            if any(getattr(item, name) != getattr(fixed, name) for name in fields):
                updates.append(fixed)

        if not updates:
            return 0

        # A migration that changes user data always gets a recoverable snapshot first.
        self.create_backup()
        with self._connect() as connection:
            for item in updates:
                connection.execute(
                    """
                    UPDATE transactions
                    SET occurred_on = ?, occurred_at = ?, purchase_date = ?,
                        source_created_at = ?, source_updated_at = ?
                    WHERE id = ?
                    """,
                    (item.occurred_on.isoformat(), item.occurred_at, item.purchase_date,
                     item.source_created_at, item.source_updated_at, item.id),
                )
            return connection.total_changes

    def exclude_system_autotransfers(self) -> int:
        """Desconsidera autotransferências identificadas em versões anteriores."""
        changed = 0
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, description, category, source_category
                FROM transactions
                WHERE COALESCE(classification_origin, '') != 'manual'
                  AND (
                    excluded = 0
                    OR category IS NULL
                    OR category != ?
                    OR expense_category IS NULL
                    OR transaction_category IS NULL
                    OR transaction_subcategory IS NULL
                  )
                """,
                (AUTO_TRANSFER_CATEGORY,),
            ).fetchall()
            for row in rows:
                is_autotransfer = (
                    normalize_description(row["category"] or row["source_category"] or "")
                    == "AUTOTRANSFERENCIA"
                    or is_automatic_transfer(row["description"])
                    or is_same_person_transfer(row["source_category"])
                )
                if not is_autotransfer:
                    continue
                connection.execute(
                    """
                    UPDATE transactions
                    SET category = ?, expense_category = ?, transaction_category = ?,
                        transaction_subcategory = ?, excluded = 1, status = 'excluded'
                    WHERE id = ?
                    """,
                    (AUTO_TRANSFER_CATEGORY, *AUTO_TRANSFER_PATH, row["id"]),
                )
                changed += 1
        return changed

    def exclude_system_card_bill_payments(self) -> int:
        """Ignora baixas de fatura e a saída correspondente entre contas próprias.

        A API identifica a entrada no cartão como ``Credit card payment``, mas a
        saída (normalmente um PIX) pode vir sem essa categoria. Um valor oposto,
        na mesma data ou em até um dia, em outra conta, é tratado como a outra
        ponta da mesma quitação de fatura.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, account_id, occurred_on, amount, source_category, excluded,
                       category, expense_category, transaction_category,
                       transaction_subcategory, classification_origin, status
                FROM transactions
                WHERE source != 'derived'
                """
            ).fetchall()
            bill_payments = [
                row for row in rows
                if Decimal(row["amount"]) > 0 and is_credit_card_bill_payment(row["source_category"])
            ]
            matched_ids = {row["id"] for row in bill_payments}
            for payment in bill_payments:
                payment_date = date.fromisoformat(payment["occurred_on"])
                payment_amount = Decimal(payment["amount"])
                for candidate in rows:
                    if candidate["account_id"] == payment["account_id"]:
                        continue
                    if Decimal(candidate["amount"]) != -payment_amount:
                        continue
                    candidate_date = date.fromisoformat(candidate["occurred_on"])
                    if abs((candidate_date - payment_date).days) <= 1:
                        matched_ids.add(candidate["id"])

            changed = 0
            for row in rows:
                if row["id"] not in matched_ids:
                    continue
                already_classified = (
                    row["category"] == AUTO_TRANSFER_CATEGORY
                    and row["expense_category"] == AUTO_TRANSFER_PATH[0]
                    and row["transaction_category"] == AUTO_TRANSFER_PATH[1]
                    and row["transaction_subcategory"] == AUTO_TRANSFER_PATH[2]
                    and row["classification_origin"] == "system"
                    and bool(row["excluded"])
                    and row["status"] == "excluded"
                )
                if already_classified:
                    continue
                connection.execute(
                    """
                    UPDATE transactions
                    SET category = ?, expense_category = ?, transaction_category = ?,
                        transaction_subcategory = ?, classification_origin = 'system',
                        excluded = 1, status = 'excluded'
                    WHERE id = ?
                    """,
                    (AUTO_TRANSFER_CATEGORY, *AUTO_TRANSFER_PATH, row["id"]),
                )
                changed += 1
        return changed

    def _backup_before_migration(self) -> None:
        """Cria uma cópia única antes de alterar um banco legado."""
        if not self.path.exists():
            return
        try:
            with sqlite3.connect(self.path) as connection:
                table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transactions'"
                ).fetchone()
                if not table:
                    return
                inbox_table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pluggy_webhook_events'"
                ).fetchone()
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(transactions)").fetchall()
                }
        except sqlite3.DatabaseError:
            return
        migration_columns = {
            "external_id",
            "category",
            "parent_id",
            "source_category",
            "expense_category",
            "transaction_category",
            "transaction_subcategory",
            "classification_origin",
            "superseded_by",
            "occurred_at",
            "source_created_at",
            "source_updated_at",
            "source_category_id",
            "provider_code",
            "provider_id",
            "operation_type",
            "operation_type_additional_info",
            "payment_method",
            "payer_name",
            "receiver_name",
            "merchant_name",
            "merchant_business_name",
            "merchant_cnpj",
            "merchant_category",
            "installment_number",
            "total_installments",
            "total_amount",
            "purchase_date",
            "exported_at",
            "export_hash",
            "source_deleted_at",
            "source_deletion_event_id",
        }
        if columns >= migration_columns and inbox_table:
            return
        backup_path = self.path.with_name(f"{self.path.name}.pre-migration.bak")
        if not backup_path.exists():
            shutil.copy2(self.path, backup_path)

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None:
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT id, source_category, category, expense_category, transaction_category,
                       transaction_subcategory, classification_origin, status, excluded,
                       parent_id, superseded_by
                FROM transactions WHERE source_key = ?
                """,
                (transaction.source_key,),
            ).fetchone()
            existing_is_local = existing and (
                existing["classification_origin"] in {"manual", "system"}
                or (existing["category"] is not None and existing["classification_origin"] is None)
            )
            existing_has_local_lifecycle = existing and (
                bool(existing["excluded"])
                or existing["status"] in {"consolidated", "split", "replaced"}
                or existing["parent_id"] is not None
                or existing["superseded_by"] is not None
            )
            if preserve_local and existing:
                transaction = replace(
                    transaction,
                    id=existing["id"],
                    source_category=(
                        transaction.source_category or existing["source_category"]
                        if existing_is_local
                        else transaction.source_category
                    ),
                    category=existing["category"] if existing_is_local else transaction.category,
                    expense_category=(
                        existing["expense_category"] if existing_is_local else transaction.expense_category
                    ),
                    transaction_category=(
                        existing["transaction_category"] if existing_is_local else transaction.transaction_category
                    ),
                    transaction_subcategory=(
                        existing["transaction_subcategory"]
                        if existing_is_local
                        else transaction.transaction_subcategory
                    ),
                    classification_origin=(
                        existing["classification_origin"] or "manual"
                        if existing_is_local
                        else transaction.classification_origin
                    ),
                    status=existing["status"] if existing_has_local_lifecycle else transaction.status,
                    excluded=bool(existing["excluded"])
                    if existing_has_local_lifecycle
                    else transaction.excluded,
                    parent_id=existing["parent_id"] if existing_has_local_lifecycle else transaction.parent_id,
                    superseded_by=(
                        existing["superseded_by"]
                        if existing_has_local_lifecycle
                        else transaction.superseded_by
                    ),
                )
            elif existing:
                transaction = replace(transaction, id=existing["id"])
            connection.execute(
                """
                INSERT INTO transactions (
                    id, source, account_id, occurred_on, description, amount, currency, original_amount, original_currency,
                    external_id, source_key, source_category, category, expense_category,
                    transaction_category, transaction_subcategory, classification_origin,
                    kind, status, excluded, parent_id, superseded_by, raw_json, occurred_at,
                    source_created_at, source_updated_at, source_category_id,
                    provider_code, provider_id, operation_type,
                    operation_type_additional_info, payment_method, payer_name,
                    receiver_name, merchant_name, merchant_business_name,
                    merchant_cnpj, merchant_category, installment_number,
                    total_installments, total_amount, purchase_date, exported_at,
                    export_hash, source_deleted_at, source_deletion_event_id
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(id) DO UPDATE SET
                    source=excluded.source,
                    account_id=excluded.account_id,
                    occurred_on=excluded.occurred_on,
                    description=excluded.description,
                    amount=excluded.amount,
                    currency=excluded.currency,
                    original_amount=excluded.original_amount,
                    original_currency=excluded.original_currency,
                    external_id=excluded.external_id,
                    source_key=excluded.source_key,
                    source_category=excluded.source_category,
                    category=excluded.category,
                    expense_category=excluded.expense_category,
                    transaction_category=excluded.transaction_category,
                    transaction_subcategory=excluded.transaction_subcategory,
                    classification_origin=excluded.classification_origin,
                    kind=excluded.kind,
                    status=excluded.status,
                    excluded=excluded.excluded,
                    parent_id=excluded.parent_id,
                    superseded_by=excluded.superseded_by,
                    raw_json=excluded.raw_json,
                    occurred_at=excluded.occurred_at,
                    source_created_at=excluded.source_created_at,
                    source_updated_at=excluded.source_updated_at,
                    source_category_id=excluded.source_category_id,
                    provider_code=excluded.provider_code,
                    provider_id=excluded.provider_id,
                    operation_type=excluded.operation_type,
                    operation_type_additional_info=excluded.operation_type_additional_info,
                    payment_method=excluded.payment_method,
                    payer_name=excluded.payer_name,
                    receiver_name=excluded.receiver_name,
                    merchant_name=excluded.merchant_name,
                    merchant_business_name=excluded.merchant_business_name,
                    merchant_cnpj=excluded.merchant_cnpj,
                    merchant_category=excluded.merchant_category,
                    installment_number=excluded.installment_number,
                    total_installments=excluded.total_installments,
                    total_amount=excluded.total_amount,
                    purchase_date=excluded.purchase_date,
                    exported_at=excluded.exported_at,
                    export_hash=excluded.export_hash,
                    source_deleted_at=excluded.source_deleted_at,
                    source_deletion_event_id=excluded.source_deletion_event_id,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (
                    transaction.id,
                    transaction.source,
                    transaction.account_id,
                    transaction.occurred_on.isoformat(),
                    transaction.description,
                    str(transaction.amount),
                    transaction.currency,
                    str(transaction.original_amount) if transaction.original_amount is not None else None,
                    transaction.original_currency,
                    transaction.external_id,
                    transaction.source_key,
                    transaction.source_category,
                    transaction.category,
                    transaction.expense_category,
                    transaction.transaction_category,
                    transaction.transaction_subcategory,
                    transaction.classification_origin,
                    transaction.kind,
                    transaction.status,
                    int(transaction.excluded),
                    transaction.parent_id,
                    transaction.superseded_by,
                    json.dumps(transaction.raw, ensure_ascii=False),
                    transaction.occurred_at,
                    transaction.source_created_at,
                    transaction.source_updated_at,
                    transaction.source_category_id,
                    transaction.provider_code,
                    transaction.provider_id,
                    transaction.operation_type,
                    transaction.operation_type_additional_info,
                    transaction.payment_method,
                    transaction.payer_name,
                    transaction.receiver_name,
                    transaction.merchant_name,
                    transaction.merchant_business_name,
                    transaction.merchant_cnpj,
                    transaction.merchant_category,
                    transaction.installment_number,
                    transaction.total_installments,
                    str(transaction.total_amount) if transaction.total_amount is not None else None,
                    transaction.purchase_date,
                    transaction.exported_at,
                    transaction.export_hash,
                    transaction.source_deleted_at,
                    transaction.source_deletion_event_id,
                ),
            )

    def mark_pluggy_transactions_deleted(
        self,
        external_ids: Iterable[str],
        event_id: str,
    ) -> int:
        """Marks Pluggy rows absent after a successful current-state lookup."""
        normalized_ids = tuple(
            dict.fromkeys(
                value for raw_id in external_ids if (value := str(raw_id).strip())
            )
        )
        if not event_id.strip():
            raise ValueError("Informe o ID do evento de exclusão")
        if not normalized_ids:
            return 0

        changed = 0
        with self._connect() as connection:
            for offset in range(0, len(normalized_ids), 500):
                batch = normalized_ids[offset : offset + 500]
                placeholders = ", ".join("?" for _ in batch)
                cursor = connection.execute(
                    f"""
                    UPDATE transactions
                    SET source_deleted_at = CURRENT_TIMESTAMP,
                        source_deletion_event_id = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE source = 'pluggy_api'
                      AND external_id IN ({placeholders})
                      AND source_deleted_at IS NULL
                    """,
                    (event_id.strip(), *batch),
                )
                changed += cursor.rowcount
        return changed

    def upsert_many(self, transactions: Iterable[Transaction]) -> None:
        for transaction in transactions:
            self.upsert(transaction)

    def import_bradesco_transactions(self, transactions: Iterable[Transaction]) -> dict[str, Any]:
        """Reimporta a mesma fatura corrigindo datas, sem apagar decisões locais."""
        items = {item.source_key: item for item in transactions}
        if any(item.source != "bradesco_pdf" for item in items.values()):
            raise ValueError("Esta importação aceita apenas transações de fatura Bradesco")
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM transactions WHERE source = 'bradesco_pdf'").fetchall()
        existing = {row["source_key"]: self._from_row(row) for row in rows}
        writes: list[Transaction] = []
        inserted = updated = unchanged = corrected_dates = 0
        for key, incoming in items.items():
            previous = existing.get(key)
            if previous is None:
                writes.append(incoming)
                inserted += 1
                continue
            # Stable PDF row identity stays unchanged when the reporting date changes.
            # Keep all local state, including export identity/hash and derived links.
            refreshed = replace(
                previous,
                occurred_on=incoming.occurred_on,
                occurred_at=incoming.occurred_at,
                purchase_date=incoming.purchase_date,
                installment_number=incoming.installment_number,
                total_installments=incoming.total_installments,
                raw={**previous.raw, **incoming.raw},
            )
            if refreshed == previous:
                unchanged += 1
                continue
            corrected_dates += previous.occurred_on != refreshed.occurred_on
            updated += 1
            writes.append(refreshed)
        backup = self.create_backup() if updated else None
        self.upsert_many(writes)
        related_updated = self._backfill_consolidated_temporal_data() if corrected_dates else 0
        return {
            "inserted": inserted,
            "updated": updated,
            "unchanged": unchanged,
            "corrected_dates": corrected_dates,
            "related_updated": related_updated,
            "backup_path": str(backup) if backup else None,
        }

    def delete_source(self, source: str) -> int:
        """Remove registros de uma fonte que deixou de ser canônica.

        A sincronização pela API oficial não deve manter cópias históricas do
        coletor visual na lista operacional. A chamada é deliberadamente
        explícita para que uma limpeza de fonte nunca aconteça durante um
        ``upsert`` comum.
        """
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM transaction_tags WHERE transaction_id IN (SELECT id FROM transactions WHERE source = ?)",
                (source,),
            )
            cursor = connection.execute("DELETE FROM transactions WHERE source = ?", (source,))
            return cursor.rowcount

    def list_tags(self, transaction_id: str) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT tag FROM transaction_tags WHERE transaction_id = ? ORDER BY tag COLLATE NOCASE",
                (transaction_id,),
            ).fetchall()
        return [str(row["tag"]) for row in rows]

    def set_tags(self, transaction_id: str, tags: Iterable[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for value in tags:
            tag = " ".join(str(value).strip().split())[:40]
            key = tag.casefold()
            if not tag or key in seen:
                continue
            seen.add(key)
            cleaned.append(tag)
        if len(cleaned) > 20:
            raise ValueError("Use no máximo 20 tags por transação")
        with self._connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM transactions WHERE id = ?", (transaction_id,)
            ).fetchone()
            if not exists:
                raise KeyError(transaction_id)
            connection.execute(
                "DELETE FROM transaction_tags WHERE transaction_id = ?", (transaction_id,)
            )
            connection.executemany(
                "INSERT INTO transaction_tags (transaction_id, tag) VALUES (?, ?)",
                [(transaction_id, tag) for tag in cleaned],
            )
        return sorted(cleaned, key=str.casefold)

    def upsert_many_fallback(
        self,
        transactions: Iterable[Transaction],
        *,
        primary_sources: tuple[str, ...] = (),
    ) -> None:
        """Insere dados do fallback sem recriar cópias da fonte principal."""
        for transaction in transactions:
            if primary_sources and len(self._matching_rows(transaction, primary_sources)) == 1:
                continue
            self.upsert(transaction)

    def upsert_many_reconciled(
        self,
        transactions: Iterable[Transaction],
        *,
        legacy_sources: tuple[str, ...] = (),
    ) -> None:
        """Atualiza registros novos e reconcilia uma fonte legada sem apagar histórico.

        A coleta antiga do Meu Pluggy não possuía o ID oficial da transação. Quando
        a API encontra uma transação com os mesmos dados básicos e descrição, ela
        passa a ser a representação oficial sem perder uma eventual edição local.
        O registro legado fica marcado como ``replaced`` para auditoria, mas não
        aparece na listagem operacional nem pode ser exportado.
        """
        reconciled_ids: set[str] = set()
        for transaction in transactions:
            if legacy_sources:
                matches = self._matching_rows(
                    transaction,
                    legacy_sources,
                    excluded_ids=reconciled_ids,
                )
                if len(matches) == 1:
                    legacy = self._from_row(matches[0])
                    reconciled_ids.add(legacy.id)
                    existing_api = self._get_by_source_key(transaction.source_key)
                    if existing_api is None:
                        self.upsert(
                            replace(
                                legacy,
                                status="replaced",
                                excluded=True,
                                superseded_by=transaction.id,
                            ),
                            preserve_local=False,
                        )
                        transaction = replace(
                            transaction,
                            category=legacy.category or transaction.category,
                            expense_category=legacy.expense_category or transaction.expense_category,
                            transaction_category=legacy.transaction_category or transaction.transaction_category,
                            transaction_subcategory=legacy.transaction_subcategory or transaction.transaction_subcategory,
                            classification_origin=legacy.classification_origin or transaction.classification_origin,
                            status=legacy.status if legacy.status not in {"pending", "replaced"} else transaction.status,
                            excluded=legacy.excluded,
                            parent_id=legacy.parent_id,
                        )
                    elif existing_api.id != legacy.id:
                        if legacy.status != "replaced" or legacy.superseded_by != existing_api.id:
                            self.upsert(
                                replace(
                                    legacy,
                                    status="replaced",
                                    excluded=True,
                                    superseded_by=existing_api.id,
                                ),
                                preserve_local=False,
                            )
                        transaction = replace(
                            transaction,
                            id=existing_api.id,
                            source_category=existing_api.source_category or transaction.source_category,
                            category=existing_api.category or legacy.category or transaction.category,
                            expense_category=existing_api.expense_category or legacy.expense_category or transaction.expense_category,
                            transaction_category=existing_api.transaction_category or legacy.transaction_category or transaction.transaction_category,
                            transaction_subcategory=existing_api.transaction_subcategory or legacy.transaction_subcategory or transaction.transaction_subcategory,
                            classification_origin=existing_api.classification_origin or legacy.classification_origin or transaction.classification_origin,
                            status=(
                                legacy.status
                                if legacy.status not in {"pending", "replaced"}
                                else (existing_api.status if existing_api.status != "pending" else transaction.status)
                            ),
                            excluded=existing_api.excluded or legacy.excluded,
                            parent_id=existing_api.parent_id or legacy.parent_id,
                        )
            self.upsert(transaction)

    def _get_by_source_key(self, source_key: str) -> Transaction | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM transactions WHERE source_key = ?", (source_key,)
            ).fetchone()
        return self._from_row(row) if row else None

    def _delete_by_id(self, transaction_id: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))

    def _reconcile_legacy(
        self,
        transaction: Transaction,
        legacy_sources: tuple[str, ...],
        reconciled_ids: set[str],
    ) -> Transaction:
        matches = self._matching_rows(
            transaction,
            legacy_sources,
            excluded_ids=reconciled_ids,
        )
        if len(matches) != 1:
            return transaction
        existing = self._from_row(matches[0])
        reconciled_ids.add(existing.id)
        return replace(
            transaction,
            id=existing.id,
            source_category=transaction.source_category or existing.source_category,
            category=existing.category or transaction.category,
            expense_category=existing.expense_category or transaction.expense_category,
            transaction_category=existing.transaction_category or transaction.transaction_category,
            transaction_subcategory=existing.transaction_subcategory or transaction.transaction_subcategory,
            classification_origin=existing.classification_origin or transaction.classification_origin,
            status=existing.status,
            excluded=existing.excluded,
            parent_id=existing.parent_id,
        )

    def _matching_rows(
        self,
        transaction: Transaction,
        sources: tuple[str, ...],
        *,
        excluded_ids: set[str] | None = None,
    ) -> list[sqlite3.Row]:
        placeholders = ", ".join("?" for _ in sources)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM transactions
                WHERE source IN ({placeholders})
                  AND amount = ?
                  AND currency = ?
                """,
                [*sources, str(transaction.amount), transaction.currency],
            ).fetchall()
        excluded_ids = excluded_ids or set()
        candidates = [
            row
            for row in rows
            if row["id"] not in excluded_ids
            and abs((date.fromisoformat(row["occurred_on"]) - transaction.occurred_on).days) <= 1
        ]
        if not candidates:
            return []

        # A descrição normalizada é a identidade mais forte disponível entre
        # a API oficial e o coletor visual. A comparação por tokens continua
        # útil para variações legítimas ("PIX recebido" vs. nome do remetente),
        # mas não deve impedir a reconciliação de duas cópias com o mesmo nome.
        exact_matches = [
            row
            for row in candidates
            if normalize_description(row["description"])
            == normalize_description(transaction.description)
        ]
        if exact_matches:
            matches = exact_matches
        else:
            same_kind_candidates = [
                row for row in candidates if row["kind"] == transaction.kind
            ]
            matches = [
                row
                for row in same_kind_candidates
                if self._descriptions_match(row["description"], transaction.description)
            ]
        if len(matches) <= 1:
            return matches

        nearest_distance = min(
            abs((date.fromisoformat(row["occurred_on"]) - transaction.occurred_on).days)
            for row in matches
        )
        return [
            row
            for row in matches
            if abs((date.fromisoformat(row["occurred_on"]) - transaction.occurred_on).days)
            == nearest_distance
        ]

    @staticmethod
    def _descriptions_match(left: str, right: str) -> bool:
        left_normalized = normalize_description(left)
        right_normalized = normalize_description(right)
        if left_normalized == right_normalized:
            return True
        ignored = {
            "A", "AS", "DA", "DAS", "DE", "DO", "DOS", "EM", "NA", "NO",
            "PARA", "PAGAMENTO", "PAGTO", "PIX", "RECEBIDA", "RECEBIDO",
            "TRANSFERENCIA", "ENVIADA", "ENVIADO", "COMPRA",
        }
        left_tokens = {token for token in left_normalized.split() if token not in ignored}
        right_tokens = {token for token in right_normalized.split() if token not in ignored}
        shared = left_tokens & right_tokens
        return len(shared) >= 2 or any(len(token) >= 6 for token in shared)

    def get(self, transaction_id: str) -> Transaction | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM transactions WHERE id = ?", (transaction_id,)
            ).fetchone()
        return self._from_row(row) if row else None

    def list(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        include_replaced: bool = False,
        include_source_deleted: bool = False,
    ) -> list[Transaction]:
        clauses: list[str] = []
        params: list[str] = []
        if start:
            clauses.append("occurred_on >= ?")
            params.append(start.isoformat())
        if end:
            clauses.append("occurred_on <= ?")
            params.append(end.isoformat())
        if not include_replaced:
            clauses.append("status != 'replaced'")
        if not include_source_deleted:
            clauses.append("source_deleted_at IS NULL")
        query = "SELECT * FROM transactions"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY occurred_on, COALESCE(occurred_at, source_created_at, source_updated_at, occurred_on), id"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._from_row(row) for row in rows]

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Transaction:
        raw = json.loads(row["raw_json"])
        status = row["status"]
        if status == "exported":
            status = _recover_legacy_exported_status(raw)
        return Transaction(
            id=row["id"],
            source=row["source"],
            account_id=row["account_id"],
            occurred_on=date.fromisoformat(row["occurred_on"]),
            description=row["description"],
            amount=Decimal(row["amount"]),
            currency=row["currency"],
            original_amount=Decimal(row["original_amount"]) if row["original_amount"] is not None else None,
            original_currency=row["original_currency"],
            external_id=row["external_id"],
            source_category=row["source_category"],
            category=row["category"],
            expense_category=row["expense_category"],
            transaction_category=row["transaction_category"],
            transaction_subcategory=row["transaction_subcategory"],
            classification_origin=row["classification_origin"],
            kind=row["kind"],
            status=status,
            excluded=bool(row["excluded"]),
            parent_id=row["parent_id"],
            superseded_by=row["superseded_by"],
            raw=raw,
            occurred_at=row["occurred_at"],
            source_created_at=row["source_created_at"],
            source_updated_at=row["source_updated_at"],
            source_category_id=row["source_category_id"],
            provider_code=row["provider_code"],
            provider_id=row["provider_id"],
            operation_type=row["operation_type"],
            operation_type_additional_info=row["operation_type_additional_info"],
            payment_method=row["payment_method"],
            payer_name=row["payer_name"],
            receiver_name=row["receiver_name"],
            merchant_name=row["merchant_name"],
            merchant_business_name=row["merchant_business_name"],
            merchant_cnpj=row["merchant_cnpj"],
            merchant_category=row["merchant_category"],
            installment_number=row["installment_number"],
            total_installments=row["total_installments"],
            total_amount=Decimal(row["total_amount"]) if row["total_amount"] is not None else None,
            purchase_date=row["purchase_date"],
            exported_at=row["exported_at"],
            export_hash=row["export_hash"],
            source_deleted_at=row["source_deleted_at"],
            source_deletion_event_id=row["source_deletion_event_id"],
        )

    def list_rules(self) -> list[ClassificationRule]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM classification_rules ORDER BY created_at, rowid"
            ).fetchall()
        return [
            ClassificationRule(
                id=row["id"],
                name=row["name"],
                match_type=row["match_type"],
                pattern=row["pattern"],
                expense_category=row["expense_category"],
                transaction_category=row["transaction_category"],
                transaction_subcategory=row["transaction_subcategory"],
                enabled=bool(row["enabled"]),
                conditions=tuple(
                    RuleCondition(item["match_type"], item["pattern"])
                    for item in json.loads(row["conditions_json"] or "[]")
                    if item.get("match_type") and item.get("pattern")
                ),
            )
            for row in rows
        ]

    def save_rule(self, rule: ClassificationRule) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO classification_rules (
                    id, name, match_type, pattern, expense_category,
                    transaction_category, transaction_subcategory, conditions_json, enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    match_type=excluded.match_type,
                    pattern=excluded.pattern,
                    expense_category=excluded.expense_category,
                    transaction_category=excluded.transaction_category,
                    transaction_subcategory=excluded.transaction_subcategory,
                    conditions_json=excluded.conditions_json,
                    enabled=excluded.enabled
                """,
                (
                    rule.id,
                    rule.name,
                    rule.match_type,
                    rule.pattern,
                    rule.expense_category,
                    rule.transaction_category,
                    rule.transaction_subcategory,
                    json.dumps(
                        [condition.__dict__ for condition in rule.conditions],
                        ensure_ascii=False,
                    ),
                    int(rule.enabled),
                ),
            )

    def delete_rule(self, rule_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM classification_rules WHERE id = ?", (rule_id,)
            )
        return cursor.rowcount > 0

    def list_exclusion_rules(self) -> list[ExclusionRule]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM exclusion_rules ORDER BY created_at, rowid"
            ).fetchall()
        return [
            ExclusionRule(
                id=row["id"],
                name=row["name"],
                match_type=row["match_type"],
                pattern=row["pattern"],
                enabled=bool(row["enabled"]),
                conditions=tuple(
                    RuleCondition(item["match_type"], item["pattern"])
                    for item in json.loads(row["conditions_json"] or "[]")
                    if item.get("match_type") and item.get("pattern")
                ),
            )
            for row in rows
        ]

    def save_exclusion_rule(self, rule: ExclusionRule) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO exclusion_rules (id, name, match_type, pattern, conditions_json, enabled)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    match_type=excluded.match_type,
                    pattern=excluded.pattern,
                    conditions_json=excluded.conditions_json,
                    enabled=excluded.enabled
                """,
                (
                    rule.id,
                    rule.name,
                    rule.match_type,
                    rule.pattern,
                    json.dumps([condition.__dict__ for condition in rule.conditions], ensure_ascii=False),
                    int(rule.enabled),
                ),
            )

    def delete_exclusion_rule(self, rule_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM exclusion_rules WHERE id = ?", (rule_id,))
        return cursor.rowcount > 0

    def save_investment_snapshots(
        self,
        investments: Iterable[dict[str, Any]],
        *,
        account_investments: Iterable[dict[str, Any]] | None = None,
        account_item_ids: Iterable[str] | None = None,
        captured_on: date | None = None,
    ) -> None:
        snapshot_date = (captured_on or datetime.now().astimezone().date()).isoformat()
        rows = list(investments)
        account_rows = list(account_investments or [])
        with self._connect() as connection:
            # A successful account scan is also a full inventory refresh for
            # account-reported balances. Record zero snapshots for pockets or
            # automatic investments no longer returned, rather than leaving
            # their previous positive value as the latest forever.
            if account_investments is not None and account_item_ids is not None:
                scanned_items = {str(item_id) for item_id in account_item_ids if item_id}
                latest_account_rows: dict[str, sqlite3.Row] = {}
                existing = connection.execute(
                    """
                    SELECT * FROM investment_snapshots
                    WHERE investment_id LIKE 'pluggy-account:%' AND captured_on <= ?
                    ORDER BY captured_on DESC
                    """,
                    (snapshot_date,),
                ).fetchall()
                for previous in existing:
                    investment_id = str(previous["investment_id"])
                    if investment_id not in latest_account_rows and str(previous["item_id"]) in scanned_items:
                        latest_account_rows[investment_id] = previous
                current_ids = {str(item.get("investment_id") or "") for item in account_rows}
                for investment_id, previous in latest_account_rows.items():
                    if investment_id in current_ids:
                        continue
                    status = str(previous["investment_status"] or "").upper()
                    if status in {"TOTAL_WITHDRAWAL", "WITHDRAWN", "REDEEMED", "CLOSED"}:
                        continue
                    raw = json.loads(previous["raw_json"] or "{}")
                    raw["snapshot_kind"] = "account_reported_balance"
                    raw["closed_by_account_refresh"] = True
                    account_rows.append(
                        {
                            **dict(previous),
                            "balance": "0",
                            "amount_profit": "0",
                            "amount_withdrawal": "0",
                            "investment_status": "CLOSED",
                            "updated_at": datetime.now().astimezone().isoformat(),
                            "raw": raw,
                        }
                    )

            rows.extend(account_rows)
            if not rows:
                return
            connection.executemany(
                """
                INSERT INTO investment_snapshots (
                    investment_id, captured_on, item_id, name, type, subtype, institution,
                    balance, currency, amount_original, amount_profit, annual_rate,
                    amount_withdrawal, due_date, grace_period_date, issuer, rate, rate_type,
                    fixed_annual_rate, investment_status, last_month_rate, last_twelve_months_rate,
                    updated_at, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(investment_id, captured_on) DO UPDATE SET
                    item_id=excluded.item_id, name=excluded.name, type=excluded.type,
                    subtype=excluded.subtype, institution=excluded.institution,
                    balance=excluded.balance, currency=excluded.currency,
                    amount_original=excluded.amount_original, amount_profit=excluded.amount_profit,
                    amount_withdrawal=excluded.amount_withdrawal, due_date=excluded.due_date,
                    grace_period_date=excluded.grace_period_date, issuer=excluded.issuer,
                    rate=excluded.rate, rate_type=excluded.rate_type,
                    fixed_annual_rate=excluded.fixed_annual_rate,
                    investment_status=excluded.investment_status,
                    annual_rate=excluded.annual_rate, last_month_rate=excluded.last_month_rate,
                    last_twelve_months_rate=excluded.last_twelve_months_rate,
                    updated_at=excluded.updated_at, raw_json=excluded.raw_json
                """,
                [
                    (
                        item["investment_id"], snapshot_date, item["item_id"], item["name"], item["type"],
                        item.get("subtype"), item.get("institution"), item["balance"], item["currency"],
                        item.get("amount_original"), item.get("amount_profit"), item.get("annual_rate"),
                        item.get("amount_withdrawal"), item.get("due_date"), item.get("grace_period_date"),
                        item.get("issuer"), item.get("rate"), item.get("rate_type"), item.get("fixed_annual_rate"),
                        item.get("investment_status"),
                        item.get("last_month_rate"), item.get("last_twelve_months_rate"), item.get("updated_at"),
                        json.dumps(
                            item.get("raw")
                            if isinstance(item.get("raw"), dict)
                            else json.loads(item["raw_json"] or "{}")
                            if item.get("raw_json")
                            else {},
                            ensure_ascii=False,
                        ),
                    )
                    for item in rows
                ],
            )

    def list_investment_snapshots(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM investment_snapshots ORDER BY captured_on, investment_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def list_manual_templates(self) -> list[ManualTemplate]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM manual_templates WHERE enabled = 1 ORDER BY created_at, rowid"
            ).fetchall()
        return [
            ManualTemplate(
                id=row["id"],
                name=row["name"],
                occurred_on=date.fromisoformat(row["occurred_on"]),
                description=row["description"],
                direction=row["direction"],
                account_id=row["account_id"],
                category=row["category"],
                enabled=bool(row["enabled"]),
            )
            for row in rows
        ]

    def save_manual_template(self, template: ManualTemplate) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO manual_templates (
                    id, name, occurred_on, description, direction,
                    account_id, category, enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    occurred_on=excluded.occurred_on,
                    description=excluded.description,
                    direction=excluded.direction,
                    account_id=excluded.account_id,
                    category=excluded.category,
                    enabled=excluded.enabled,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (
                    template.id,
                    template.name,
                    template.occurred_on.isoformat(),
                    template.description,
                    template.direction,
                    template.account_id,
                    template.category,
                    int(template.enabled),
                ),
            )

    def delete_manual_template(self, template_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM manual_templates WHERE id = ?", (template_id,)
            )
        return cursor.rowcount > 0

    def save_account(self, account: dict[str, Any]) -> None:
        account_id = str(account.get("account_id") or "").strip()
        if not account_id:
            raise ValueError("Uma conta precisa de account_id")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO accounts (
                    account_id, source, item_id, institution, type, subtype,
                    number, api_name, marketing_name, currency, alias, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          COALESCE((SELECT alias FROM accounts WHERE account_id = ?), ?), ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    source=excluded.source,
                    item_id=excluded.item_id,
                    institution=excluded.institution,
                    type=excluded.type,
                    subtype=excluded.subtype,
                    number=excluded.number,
                    api_name=excluded.api_name,
                    marketing_name=excluded.marketing_name,
                    currency=excluded.currency,
                    raw_json=excluded.raw_json,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (
                    account_id,
                    str(account.get("source") or "unknown"),
                    account.get("item_id"),
                    account.get("institution"),
                    account.get("type"),
                    account.get("subtype"),
                    account.get("number"),
                    account.get("api_name"),
                    account.get("marketing_name"),
                    account.get("currency"),
                    account_id,
                    account.get("alias"),
                    json.dumps(account.get("raw") or {}, ensure_ascii=False),
                ),
            )

    @staticmethod
    def _account_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "account_id": row["account_id"],
            "source": row["source"],
            "item_id": row["item_id"],
            "institution": row["institution"],
            "type": row["type"],
            "subtype": row["subtype"],
            "number": row["number"],
            "api_name": row["api_name"],
            "marketing_name": row["marketing_name"],
            "currency": row["currency"],
            "alias": row["alias"],
            "raw": json.loads(row["raw_json"]),
        }

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM accounts ORDER BY rowid"
            ).fetchall()
        return [self._account_from_row(row) for row in rows]

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        return self._account_from_row(row) if row is not None else None

    def set_account_alias(self, account_id: str, alias: str | None) -> None:
        account_id = account_id.strip()
        if not account_id:
            raise ValueError("Informe a conta")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO accounts (account_id, source, alias)
                VALUES (?, 'local', ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    alias=excluded.alias,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (account_id, alias.strip() if alias and alias.strip() else None),
            )

    def set_setting(self, key: str, value: str | None, *, is_secret: bool = False) -> None:
        with self._connect() as connection:
            if value is None:
                connection.execute("DELETE FROM app_settings WHERE key = ?", (key,))
            else:
                connection.execute(
                    """
                    INSERT INTO app_settings (key, value, is_secret)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value=excluded.value,
                        is_secret=excluded.is_secret,
                        updated_at=CURRENT_TIMESTAMP
                    """,
                    (key, value, int(is_secret)),
                )

    def get_setting(self, key: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else None

    def list_settings(self) -> dict[str, dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT key, value, is_secret, updated_at FROM app_settings ORDER BY key"
            ).fetchall()
        return {
            row["key"]: {
                "value": row["value"],
                "is_secret": bool(row["is_secret"]),
                "updated_at": row["updated_at"],
            }
            for row in rows
        }

    def sync_historical_entries(
        self, entries: Iterable[HistoricalEntry]
    ) -> dict[str, int]:
        """Substitui a fotografia de cada documento sem criar duplicatas.

        A chave da entrada é derivada de documento, aba, célula e componente.
        Assim, reimportar o mesmo arquivo faz upsert e também remove
        componentes que deixaram de existir na versão mais recente.
        """
        items = list(entries)
        document_ids = {entry.source_document_id for entry in items}
        if not document_ids:
            return {"inserted": 0, "updated": 0, "removed": 0}
        inserted = 0
        updated = 0
        removed = 0
        with self._connect() as connection:
            for document_id in document_ids:
                document_items = [
                    entry for entry in items if entry.source_document_id == document_id
                ]
                fingerprints = {entry.fingerprint for entry in document_items}
                existing_rows = connection.execute(
                    "SELECT fingerprint FROM historical_entries WHERE source_document_id = ?",
                    (document_id,),
                ).fetchall()
                existing = {row["fingerprint"] for row in existing_rows}
                obsolete = existing - fingerprints
                if obsolete:
                    placeholders = ", ".join("?" for _ in obsolete)
                    cursor = connection.execute(
                        f"DELETE FROM historical_entries WHERE fingerprint IN ({placeholders})",
                        tuple(obsolete),
                    )
                    removed += cursor.rowcount
                for entry in document_items:
                    if entry.fingerprint in existing:
                        updated += 1
                    else:
                        inserted += 1
                    connection.execute(
                        """
                        INSERT INTO historical_entries (
                            fingerprint, source_document_id, source_sheet_id,
                            source_sheet_name, source_cell, period, date_precision,
                            expense_category, transaction_category,
                            transaction_subcategory, component_index, amount,
                            formula, effective_cell_value, parse_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(fingerprint) DO UPDATE SET
                            source_document_id=excluded.source_document_id,
                            source_sheet_id=excluded.source_sheet_id,
                            source_sheet_name=excluded.source_sheet_name,
                            source_cell=excluded.source_cell,
                            period=excluded.period,
                            date_precision=excluded.date_precision,
                            expense_category=excluded.expense_category,
                            transaction_category=excluded.transaction_category,
                            transaction_subcategory=excluded.transaction_subcategory,
                            component_index=excluded.component_index,
                            amount=excluded.amount,
                            formula=excluded.formula,
                            effective_cell_value=excluded.effective_cell_value,
                            parse_status=excluded.parse_status,
                            updated_at=CURRENT_TIMESTAMP
                        """,
                        (
                            entry.fingerprint,
                            entry.source_document_id,
                            entry.source_sheet_id,
                            entry.source_sheet_name,
                            entry.source_cell,
                            entry.period,
                            entry.date_precision,
                            entry.expense_category,
                            entry.transaction_category,
                            entry.transaction_subcategory,
                            entry.component_index,
                            str(entry.amount),
                            entry.formula,
                            str(entry.effective_cell_value),
                            entry.parse_status,
                        ),
                    )
        return {"inserted": inserted, "updated": updated, "removed": removed}

    def list_historical_entries(
        self, source_document_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM historical_entries"
        params: tuple[str, ...] = ()
        if source_document_id:
            query += " WHERE source_document_id = ?"
            params = (source_document_id,)
        query += " ORDER BY period, source_cell, component_index"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            {
                "fingerprint": row["fingerprint"],
                "source_document_id": row["source_document_id"],
                "source_sheet_id": row["source_sheet_id"],
                "source_sheet_name": row["source_sheet_name"],
                "source_cell": row["source_cell"],
                "period": row["period"],
                "date_precision": row["date_precision"],
                "expense_category": row["expense_category"],
                "transaction_category": row["transaction_category"],
                "transaction_subcategory": row["transaction_subcategory"],
                "component_index": row["component_index"],
                "amount": row["amount"],
                "formula": row["formula"],
                "effective_cell_value": row["effective_cell_value"],
                "parse_status": row["parse_status"],
            }
            for row in rows
        ]
