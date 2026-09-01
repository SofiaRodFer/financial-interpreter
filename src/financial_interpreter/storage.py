from __future__ import annotations

import json
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path
from dataclasses import replace
from typing import Iterable

from .classification_rules import ClassificationRule
from .domain import Transaction, normalize_description
from .manual_templates import ManualTemplate


class TransactionStore:
    def __init__(self, path: str | Path = "data/financial_interpreter.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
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
                    raw_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(occurred_on)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_transactions_external ON transactions(source, external_id)"
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(transactions)").fetchall()
            }
            added_columns: set[str] = set()
            for column in (
                "source_category",
                "expense_category",
                "transaction_category",
                "transaction_subcategory",
                "classification_origin",
            ):
                if column not in columns:
                    connection.execute(f"ALTER TABLE transactions ADD COLUMN {column} TEXT")
                    added_columns.add(column)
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
                description = normalize_description(row["description"])
                imported_category = normalize_description(
                    row["category"] or row["source_category"] or ""
                )
                is_bill_payment = "FATURA" in description and any(
                    token in description.split()
                    for token in ("PAGAMENTO", "PAGTO", "PGTO", "PAG")
                )
                if (
                    imported_category == "AUTOTRANSFERENCIA"
                    or "SOFIA RODRIGUES FERREIRA" in description
                    or is_bill_payment
                ):
                    connection.execute(
                        """
                        UPDATE transactions
                        SET category = 'Autotransferência', classification_origin = 'system'
                        WHERE id = ?
                        """,
                        (row["id"],),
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

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None:
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT id, source_category, category, expense_category, transaction_category,
                       transaction_subcategory, classification_origin
                FROM transactions WHERE source_key = ?
                """,
                (transaction.source_key,),
            ).fetchone()
            existing_is_local = existing and (
                existing["classification_origin"] in {"manual", "system"}
                or (existing["category"] is not None and existing["classification_origin"] is None)
            )
            if preserve_local and existing_is_local:
                transaction = replace(
                    transaction,
                    id=existing["id"],
                    source_category=transaction.source_category or existing["source_category"],
                    category=existing["category"],
                    expense_category=existing["expense_category"],
                    transaction_category=existing["transaction_category"],
                    transaction_subcategory=existing["transaction_subcategory"],
                    classification_origin=existing["classification_origin"] or "manual",
                )
            elif existing:
                transaction = replace(transaction, id=existing["id"])
            connection.execute(
                """
                INSERT INTO transactions (
                    id, source, account_id, occurred_on, description, amount, currency,
                    external_id, source_key, source_category, category, expense_category,
                    transaction_category, transaction_subcategory, classification_origin,
                    kind, status, excluded, parent_id, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source=excluded.source,
                    account_id=excluded.account_id,
                    occurred_on=excluded.occurred_on,
                    description=excluded.description,
                    amount=excluded.amount,
                    currency=excluded.currency,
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
                    raw_json=excluded.raw_json,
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
                    json.dumps(transaction.raw, ensure_ascii=False),
                ),
            )

    def upsert_many(self, transactions: Iterable[Transaction]) -> None:
        for transaction in transactions:
            self.upsert(transaction)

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
        """Atualiza registros novos e reaproveita IDs de uma fonte legada quando possível.

        A coleta antiga do Meu Pluggy não possuía o ID oficial da transação. Quando
        a API encontra uma transação com os mesmos dados básicos e descrição, ela
        passa a ser a representação oficial sem perder uma eventual edição local.
        Registros ambíguos permanecem intactos para evitar juntar lançamentos
        diferentes por engano.
        """
        reconciled_ids: set[str] = set()
        for transaction in transactions:
            if legacy_sources:
                transaction = self._reconcile_legacy(transaction, legacy_sources, reconciled_ids)
                existing_api = self._get_by_source_key(transaction.source_key)
                if existing_api and existing_api.id != transaction.id:
                    legacy = self.get(transaction.id)
                    if legacy:
                        transaction = replace(
                            transaction,
                            id=existing_api.id,
                            source_category=existing_api.source_category or transaction.source_category,
                            category=legacy.category or existing_api.category or transaction.category,
                            expense_category=legacy.expense_category or existing_api.expense_category or transaction.expense_category,
                            transaction_category=legacy.transaction_category or existing_api.transaction_category or transaction.transaction_category,
                            transaction_subcategory=legacy.transaction_subcategory or existing_api.transaction_subcategory or transaction.transaction_subcategory,
                            classification_origin=legacy.classification_origin or existing_api.classification_origin or transaction.classification_origin,
                            status=legacy.status if legacy.status != "pending" else existing_api.status,
                            excluded=legacy.excluded or existing_api.excluded,
                            parent_id=legacy.parent_id or existing_api.parent_id,
                        )
                        self._delete_by_id(legacy.id)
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
            "TRANSFERENCIA", "TRANSFERENCIA", "ENVIADA", "ENVIADO", "COMPRA",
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

    def list(self, start: date | None = None, end: date | None = None) -> list[Transaction]:
        clauses: list[str] = []
        params: list[str] = []
        if start:
            clauses.append("occurred_on >= ?")
            params.append(start.isoformat())
        if end:
            clauses.append("occurred_on <= ?")
            params.append(end.isoformat())
        query = "SELECT * FROM transactions"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY occurred_on, id"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._from_row(row) for row in rows]

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Transaction:
        return Transaction(
            id=row["id"],
            source=row["source"],
            account_id=row["account_id"],
            occurred_on=date.fromisoformat(row["occurred_on"]),
            description=row["description"],
            amount=Decimal(row["amount"]),
            currency=row["currency"],
            external_id=row["external_id"],
            source_category=row["source_category"],
            category=row["category"],
            expense_category=row["expense_category"],
            transaction_category=row["transaction_category"],
            transaction_subcategory=row["transaction_subcategory"],
            classification_origin=row["classification_origin"],
            kind=row["kind"],
            status=row["status"],
            excluded=bool(row["excluded"]),
            parent_id=row["parent_id"],
            raw=json.loads(row["raw_json"]),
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
            )
            for row in rows
        ]

    def save_rule(self, rule: ClassificationRule) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO classification_rules (
                    id, name, match_type, pattern, expense_category,
                    transaction_category, transaction_subcategory, enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    match_type=excluded.match_type,
                    pattern=excluded.pattern,
                    expense_category=excluded.expense_category,
                    transaction_category=excluded.transaction_category,
                    transaction_subcategory=excluded.transaction_subcategory,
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
                    int(rule.enabled),
                ),
            )

    def delete_rule(self, rule_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM classification_rules WHERE id = ?", (rule_id,)
            )
        return cursor.rowcount > 0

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
