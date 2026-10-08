from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.normalization import normalize_transaction

from .account_persistence import persist_transaction_accounts
from .ports import TransactionSyncRepository
from .rule_application import TransactionRuleApplicationService


class TransactionSyncResult(Protocol):
    status: str
    records: list[dict[str, Any]]
    message: str


class TransactionSyncConnector(Protocol):
    async def sync(self) -> TransactionSyncResult: ...


@dataclass(frozen=True)
class TransactionSyncSummary:
    status: str
    count: int
    message: str
    source: str


class TransactionSyncService:
    """Collects a provider batch and persists it through explicit finance ports."""

    def __init__(
        self,
        repository: TransactionSyncRepository,
        rule_application: TransactionRuleApplicationService,
    ) -> None:
        self.repository = repository
        self.rule_application = rule_application

    def apply_incremental_api_records(self, records: list[dict[str, Any]]) -> int:
        """Applies a fetched Pluggy batch without global full-sync side effects."""
        if not records:
            return 0
        normalized = self._normalize_records(records, "api")
        persist_transaction_accounts(self.repository, normalized)
        self.repository.upsert_many(normalized)
        self.repository.exclude_system_card_bill_payments()
        return len(normalized)

    async def sync(
        self,
        primary: TransactionSyncConnector,
        *,
        mode: str,
        fallback: TransactionSyncConnector | None = None,
    ) -> TransactionSyncSummary:
        active_mode = mode
        fallback_message = ""
        try:
            result = await primary.sync()
        except Exception as primary_error:
            if fallback is None or mode != "api":
                raise
            try:
                result = await fallback.sync()
                active_mode = "browser"
                fallback_message = " API oficial indisponível; dados obtidos pelo Meu Pluggy de fallback."
            except Exception as fallback_error:
                raise fallback_error from primary_error

        normalized = self._normalize_records(result.records, active_mode)
        persist_transaction_accounts(self.repository, normalized)
        for account in getattr(result, "accounts", []):
            self.repository.save_account(account)
        if active_mode == "api":
            self.repository.save_investment_snapshots(
                getattr(result, "investments", []),
                account_investments=getattr(result, "account_investments", None),
                account_item_ids=getattr(result, "account_item_ids", None),
            )
            # The official API is canonical after a successful collection.
            self.repository.delete_source("meu_pluggy")
            self.repository.upsert_many(normalized)
        else:
            self.repository.upsert_many_fallback(
                normalized,
                primary_sources=("pluggy_api",),
            )
        self.repository.exclude_system_card_bill_payments()
        return TransactionSyncSummary(
            status=result.status,
            count=len(normalized),
            message=f"{result.message}{fallback_message}".strip(),
            source=active_mode,
        )

    def _normalize_records(
        self,
        records: list[dict[str, Any]],
        mode: str,
    ) -> list[Transaction]:
        fallback_source = "pluggy_api" if mode == "api" else "meu_pluggy"
        return self.rule_application.apply(
            [
                normalize_transaction(
                    raw,
                    source=str(raw.get("source") or fallback_source),
                    account_id=str(raw.get("account_id") or "unknown"),
                )
                for raw in records
            ]
        )
