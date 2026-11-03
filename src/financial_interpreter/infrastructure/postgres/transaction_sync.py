"""PostgreSQL adapters for provider synchronization and source-presence events."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.normalization import (
    AUTO_TRANSFER_CATEGORY,
    AUTO_TRANSFER_PATH,
    is_credit_card_bill_payment,
)

from ...modules.finance.ports import (
    TransactionSourcePresenceRepository,
    TransactionSyncRepository,
)
from ...modules.finance.provider_transaction_matching import (
    match_provider_transaction_candidates,
)
from .account_persistence import PostgresAccountPersistenceRepository
from .mappers import TRANSACTION_SELECT_COLUMNS, transaction_from_postgres_row
from .session import PostgresDatabase
from .transaction_writes import PostgresTransactionWriteRepository

_SNAPSHOT_FIELDS = (
    "investment_id",
    "captured_on",
    "item_id",
    "name",
    "type",
    "subtype",
    "institution",
    "balance",
    "currency",
    "amount_original",
    "amount_profit",
    "amount_withdrawal",
    "due_date",
    "grace_period_date",
    "issuer",
    "rate",
    "rate_type",
    "fixed_annual_rate",
    "investment_status",
    "annual_rate",
    "last_month_rate",
    "last_twelve_months_rate",
    "updated_at",
    "raw_json",
)
_SNAPSHOT_SELECT_COLUMNS = ", ".join(_SNAPSHOT_FIELDS)
_SNAPSHOT_UPDATES = ", ".join(
    f"{field} = EXCLUDED.{field}" for field in _SNAPSHOT_FIELDS[2:]
)


class PostgresTransactionSyncRepository(
    TransactionSyncRepository, TransactionSourcePresenceRepository
):
    """Persist Pluggy batches and reversible presence changes for one owner."""

    __slots__ = ("_accounts", "_database", "_owner_id", "_writer")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))
        self._accounts = PostgresAccountPersistenceRepository(database, self._owner_id)
        self._writer = PostgresTransactionWriteRepository(database, self._owner_id)

    def list_accounts(self) -> list[dict[str, Any]]:
        return self._accounts.list_accounts()

    def save_account(self, account: dict[str, Any]) -> None:
        self._accounts.save_account(account)

    def upsert_many(self, transactions: Iterable[Transaction]) -> None:
        self._writer.upsert_many(transactions, preserve_local=True)

    def upsert_many_fallback(
        self,
        transactions: Iterable[Transaction],
        *,
        primary_sources: tuple[str, ...] = (),
    ) -> None:
        for transaction in transactions:
            if (
                primary_sources
                and len(self._matching_rows(transaction, primary_sources)) == 1
            ):
                continue
            self._writer.upsert(transaction)

    def delete_source(self, source: str) -> int:
        """Remove an obsolete provider source without leaving dangling relations."""
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                "SELECT id FROM finance.transactions "
                "WHERE owner_id = %s AND source = %s",
                (self._owner_id, source),
            ).fetchall()
            transaction_ids = [row[0] for row in rows]
            if not transaction_ids:
                return 0

            dependents = connection.execute(
                """
                SELECT id FROM finance.transactions
                WHERE owner_id = %s
                  AND id <> ALL(%s)
                  AND (parent_id = ANY(%s) OR superseded_by = ANY(%s))
                LIMIT 1
                """,
                (
                    self._owner_id,
                    transaction_ids,
                    transaction_ids,
                    transaction_ids,
                ),
            ).fetchone()
            if dependents is not None:
                raise ValueError(
                    "A fonte possui transações relacionadas; reconcilie os vínculos antes de removê-la"
                )

            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (self._owner_id, transaction_ids),
            )
            cursor = connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = ANY(%s)",
                (self._owner_id, transaction_ids),
            )
            return cursor.rowcount

    def save_investment_snapshots(
        self,
        investments: Iterable[dict[str, Any]],
        *,
        account_investments: Iterable[dict[str, Any]] | None = None,
        account_item_ids: Iterable[str] | None = None,
    ) -> None:
        snapshot_date = datetime.now().astimezone().date()
        rows = list(investments)
        account_rows = list(account_investments or [])

        with self._database.owner_transaction(self._owner_id) as connection:
            if account_investments is not None and account_item_ids is not None:
                scanned_items = {
                    str(item_id) for item_id in account_item_ids if item_id
                }
                previous_rows = connection.execute(
                    f"SELECT {_SNAPSHOT_SELECT_COLUMNS} "
                    "FROM finance.investment_snapshots "
                    "WHERE owner_id = %s AND investment_id LIKE 'pluggy-account:%%' "
                    "AND captured_on <= %s ORDER BY captured_on DESC",
                    (self._owner_id, snapshot_date),
                ).fetchall()
                latest_by_id: dict[str, dict[str, Any]] = {}
                for row in previous_rows:
                    previous = dict(zip(_SNAPSHOT_FIELDS, row, strict=True))
                    investment_id = str(previous["investment_id"])
                    if (
                        investment_id not in latest_by_id
                        and str(previous["item_id"]) in scanned_items
                    ):
                        latest_by_id[investment_id] = previous

                current_ids = {
                    str(item.get("investment_id") or "") for item in account_rows
                }
                for investment_id, previous in latest_by_id.items():
                    if investment_id in current_ids:
                        continue
                    status = str(previous["investment_status"] or "").upper()
                    if status in {
                        "TOTAL_WITHDRAWAL",
                        "WITHDRAWN",
                        "REDEEMED",
                        "CLOSED",
                    }:
                        continue
                    raw = self._snapshot_raw(previous.get("raw_json"))
                    raw["snapshot_kind"] = "account_reported_balance"
                    raw["closed_by_account_refresh"] = True
                    account_rows.append(
                        {
                            **previous,
                            "balance": "0",
                            "amount_profit": "0",
                            "amount_withdrawal": "0",
                            "investment_status": "CLOSED",
                            "updated_at": datetime.now().astimezone().isoformat(),
                            "raw": raw,
                        }
                    )

            rows.extend(account_rows)
            values = [self._snapshot_values(item, snapshot_date) for item in rows]
            if not values:
                return

            columns = ", ".join(("owner_id", *_SNAPSHOT_FIELDS))
            placeholders = ", ".join(
                (
                    "%s",
                    *(
                        "%s::jsonb" if field == "raw_json" else "%s"
                        for field in _SNAPSHOT_FIELDS
                    ),
                )
            )
            connection.cursor().executemany(
                f"INSERT INTO finance.investment_snapshots ({columns}) "
                f"VALUES ({placeholders}) "
                "ON CONFLICT (owner_id, investment_id, captured_on) "
                f"DO UPDATE SET {_SNAPSHOT_UPDATES}",
                [(self._owner_id, *item) for item in values],
            )

    def exclude_system_card_bill_payments(self) -> int:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """
                SELECT id, account_id, occurred_on, amount, source_category,
                       category, expense_category, transaction_category,
                       transaction_subcategory, classification_origin, status,
                       excluded
                FROM finance.transactions
                WHERE owner_id = %s AND source != 'derived'
                """,
                (self._owner_id,),
            ).fetchall()
            columns = (
                "id",
                "account_id",
                "occurred_on",
                "amount",
                "source_category",
                "category",
                "expense_category",
                "transaction_category",
                "transaction_subcategory",
                "classification_origin",
                "status",
                "excluded",
            )
            transactions = [dict(zip(columns, row, strict=True)) for row in rows]
            bill_payments = [
                item
                for item in transactions
                if Decimal(item["amount"]) > 0
                and is_credit_card_bill_payment(item["source_category"])
            ]
            matched_ids = {item["id"] for item in bill_payments}
            for payment in bill_payments:
                for candidate in transactions:
                    if candidate["account_id"] == payment["account_id"]:
                        continue
                    if Decimal(candidate["amount"]) != -Decimal(payment["amount"]):
                        continue
                    if (
                        abs((candidate["occurred_on"] - payment["occurred_on"]).days)
                        <= 1
                    ):
                        matched_ids.add(candidate["id"])

            rows_to_update = []
            for item in transactions:
                if item["id"] not in matched_ids:
                    continue
                if item["classification_origin"] == "manual":
                    continue
                already_classified = (
                    item["category"] == AUTO_TRANSFER_CATEGORY
                    and item["expense_category"] == AUTO_TRANSFER_PATH[0]
                    and item["transaction_category"] == AUTO_TRANSFER_PATH[1]
                    and item["transaction_subcategory"] == AUTO_TRANSFER_PATH[2]
                    and item["classification_origin"] == "system"
                    and bool(item["excluded"])
                    and item["status"] == "excluded"
                )
                if not already_classified:
                    rows_to_update.append(item["id"])

            if not rows_to_update:
                return 0
            cursor = connection.execute(
                """
                UPDATE finance.transactions
                SET category = %s, expense_category = %s,
                    transaction_category = %s, transaction_subcategory = %s,
                    classification_origin = 'system', excluded = TRUE,
                    status = 'excluded',
                    updated_at = to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
                WHERE owner_id = %s AND id = ANY(%s)
                """,
                (
                    AUTO_TRANSFER_CATEGORY,
                    *AUTO_TRANSFER_PATH,
                    self._owner_id,
                    rows_to_update,
                ),
            )
            return cursor.rowcount

    def mark_pluggy_transactions_deleted(
        self,
        external_ids: Iterable[str],
        event_id: str,
    ) -> int:
        normalized_ids = tuple(
            dict.fromkeys(
                value for raw_id in external_ids if (value := str(raw_id).strip())
            )
        )
        normalized_event_id = event_id.strip()
        if not normalized_event_id:
            raise ValueError("Informe o ID do evento de exclusão")
        if not normalized_ids:
            return 0

        with self._database.owner_transaction(self._owner_id) as connection:
            cursor = connection.execute(
                """
                UPDATE finance.transactions
                SET source_deleted_at = to_char(
                        now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'
                    ),
                    source_deletion_event_id = %s,
                    updated_at = to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
                WHERE owner_id = %s AND source = 'pluggy_api'
                  AND external_id = ANY(%s) AND source_deleted_at IS NULL
                """,
                (normalized_event_id, self._owner_id, list(normalized_ids)),
            )
            return cursor.rowcount

    def _matching_rows(
        self,
        transaction: Transaction,
        sources: tuple[str, ...],
    ) -> list[Transaction]:
        rows = self._database.owner_transaction(self._owner_id)
        with rows as connection:
            candidates = connection.execute(
                f"SELECT {TRANSACTION_SELECT_COLUMNS} FROM finance.transactions "
                "WHERE owner_id = %s AND source = ANY(%s) "
                "AND amount = %s AND currency = %s",
                (
                    self._owner_id,
                    list(sources),
                    transaction.amount,
                    transaction.currency,
                ),
            ).fetchall()
        return match_provider_transaction_candidates(
            transaction,
            [transaction_from_postgres_row(row) for row in candidates],
        )

    @staticmethod
    def _snapshot_raw(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, str) and value:
            decoded = json.loads(value)
            if isinstance(decoded, dict):
                return decoded
        return {}

    @classmethod
    def _snapshot_values(
        cls,
        item: dict[str, Any],
        snapshot_date: date,
    ) -> tuple[Any, ...]:
        raw = item.get("raw")
        if not isinstance(raw, dict):
            raw = cls._snapshot_raw(item.get("raw_json"))
        values = {
            "investment_id": item["investment_id"],
            "captured_on": snapshot_date,
            "item_id": item["item_id"],
            "name": item["name"],
            "type": item["type"],
            "subtype": item.get("subtype"),
            "institution": item.get("institution"),
            "balance": item["balance"],
            "currency": item["currency"],
            "amount_original": item.get("amount_original"),
            "amount_profit": item.get("amount_profit"),
            "amount_withdrawal": item.get("amount_withdrawal"),
            "due_date": item.get("due_date"),
            "grace_period_date": item.get("grace_period_date"),
            "issuer": item.get("issuer"),
            "rate": item.get("rate"),
            "rate_type": item.get("rate_type"),
            "fixed_annual_rate": item.get("fixed_annual_rate"),
            "investment_status": item.get("investment_status"),
            "annual_rate": item.get("annual_rate"),
            "last_month_rate": item.get("last_month_rate"),
            "last_twelve_months_rate": item.get("last_twelve_months_rate"),
            "updated_at": item.get("updated_at"),
            "raw_json": json.dumps(raw, ensure_ascii=False),
        }
        return tuple(values[field] for field in _SNAPSHOT_FIELDS)
