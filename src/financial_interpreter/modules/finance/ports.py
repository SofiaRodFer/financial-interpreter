from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from financial_interpreter.connectors.sheet_history import (
    HistoricalEntry,
    HistoryParseResult,
)
from financial_interpreter.modules.finance.classification_rules import (
    ClassificationRule,
    ExclusionRule,
)
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.manual_templates import ManualTemplate

from .account_persistence import AccountPersistenceRepository


class TransactionQueryRepository(Protocol):
    """Read operations required by the transaction-list use case."""

    def list(
        self,
        start: date | None = None,
        end: date | None = None,
        *,
        include_replaced: bool = False,
        include_source_deleted: bool = False,
    ) -> list[Transaction]: ...


class TransactionSourcePresenceRepository(Protocol):
    """Records provider-side absence without changing financial lifecycle state."""

    def mark_pluggy_transactions_deleted(
        self,
        external_ids: Iterable[str],
        event_id: str,
    ) -> int: ...


class TransactionListingRepository(TransactionQueryRepository, Protocol):
    """Financial listing reads, including account aliases used for display."""

    def list_accounts(self) -> list[dict[str, Any]]: ...


class TransactionAnalysisRepository(Protocol):
    """Financial history and snapshots required by the analysis use case."""

    def list(self) -> list[Transaction]: ...

    def list_investment_snapshots(self) -> list[dict[str, Any]]: ...


class TransactionDetailRepository(Protocol):
    """Reads the joined financial context needed to render a transaction detail."""

    def get(self, transaction_id: str) -> Transaction | None: ...

    def list(
        self,
        *,
        include_replaced: bool = False,
        include_source_deleted: bool = False,
    ) -> list[Transaction]: ...

    def list_accounts(self) -> list[dict[str, Any]]: ...


class TransactionClassificationRepository(Protocol):
    """Read and write operations required by explicit manual classification."""

    def get(self, transaction_id: str) -> Transaction | None: ...

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...


class TransactionLifecycleRepository(Protocol):
    """Read and write operations for explicit exclude/restore decisions."""

    def get(self, transaction_id: str) -> Transaction | None: ...

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...


class TransactionCompositionRepository(Protocol):
    """Reads and stores transactions during explicit join and split operations."""

    def get(self, transaction_id: str) -> Transaction | None: ...

    def save_composition(
        self, transactions: Iterable[Transaction], *, originals: Iterable[Transaction]
    ) -> None: ...


class TransactionTagRepository(Protocol):
    """Reads and replaces user tags attached to a transaction."""

    def list_tags(self, transaction_id: str) -> list[str]: ...

    def set_tags(self, transaction_id: str, tags: Iterable[str]) -> list[str]: ...


class ManualTransactionRepository(AccountPersistenceRepository, Protocol):
    """Persistence required to create a user-entered transaction."""

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...


class ManualTemplateRepository(Protocol):
    """CRUD operations required by reusable manual transaction templates."""

    def list_manual_templates(self) -> list[ManualTemplate]: ...

    def save_manual_template(self, template: ManualTemplate) -> None: ...

    def delete_manual_template(self, template_id: str) -> bool: ...


class TransactionRuleRepository(Protocol):
    """Rule reads required when new or existing transactions are evaluated."""

    def list_rules(self) -> list[ClassificationRule]: ...

    def list_exclusion_rules(self) -> list[ExclusionRule]: ...


class ClassificationRuleManagementRepository(Protocol):
    """Persistent operations required to create and change classification rules."""

    def list_rules(self) -> list[ClassificationRule]: ...

    def save_rule(self, rule: ClassificationRule) -> None: ...

    def delete_rule(self, rule_id: str) -> bool: ...


class ExclusionRuleManagementRepository(Protocol):
    """Persistent operations required to create and change exclusion rules."""

    def list_exclusion_rules(self) -> list[ExclusionRule]: ...

    def save_exclusion_rule(self, rule: ExclusionRule) -> None: ...

    def delete_exclusion_rule(self, rule_id: str) -> bool: ...


class TransactionRuleReapplicationRepository(Protocol):
    """Transactions that can be evaluated again after a rule set changes."""

    def list(self) -> list[Transaction]: ...

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...


class TransactionSyncRepository(AccountPersistenceRepository, Protocol):
    """Persistence effects needed after collecting a provider transaction batch."""

    def save_investment_snapshots(
        self,
        investments: Iterable[dict[str, Any]],
        *,
        account_investments: Iterable[dict[str, Any]] | None = None,
        account_item_ids: Iterable[str] | None = None,
    ) -> None: ...

    def delete_source(self, source: str) -> int: ...

    def upsert_many(self, transactions: Iterable[Transaction]) -> None: ...

    def upsert_many_fallback(
        self,
        transactions: Iterable[Transaction],
        *,
        primary_sources: tuple[str, ...] = (),
    ) -> None: ...

    def exclude_system_card_bill_payments(self) -> int: ...


class CSVTransactionImportRepository(AccountPersistenceRepository, Protocol):
    """Persistence required by the CSV transaction import use case."""

    def upsert_many(self, transactions: Iterable[Transaction]) -> None: ...


class BradescoTransactionImportRepository(AccountPersistenceRepository, Protocol):
    """Persistence required to import and reconcile Bradesco statement rows."""

    def import_bradesco_transactions(
        self,
        transactions: Iterable[Transaction],
    ) -> dict[str, Any]: ...


class TransactionSheetExportRepository(Protocol):
    """Local transaction and alias state needed by Google Sheets export."""

    def list(
        self,
        *,
        include_replaced: bool = False,
        include_source_deleted: bool = False,
    ) -> list[Transaction]: ...

    def list_accounts(self) -> list[dict[str, Any]]: ...

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...


class GoogleSheetsTransactionGateway(Protocol):
    """Google Sheets operations used by the transaction export use case."""

    def export_hash(self, transaction: Transaction) -> str: ...

    def preview_transactions(self, transactions: Iterable[Transaction]) -> dict[str, Any]: ...

    def sync_transactions(self, transactions: Iterable[Transaction]) -> dict[str, Any]: ...


class HistoricalSheetImportRepository(Protocol):
    """Historical-sheet rows stored as the app's operational financial history."""

    def sync_historical_entries(
        self,
        entries: Iterable[HistoricalEntry],
    ) -> dict[str, int]: ...


class HistoricalEntriesRepository(Protocol):
    """Lists persisted historical-sheet rows for one owner."""

    def list_historical_entries(
        self, source_document_id: str | None = None
    ) -> list[dict[str, Any]]: ...


class GoogleSheetsHistoryReader(Protocol):
    """Reads and parses the configured historical worksheet."""

    def read_history(self, *, worksheet: str, year: int) -> HistoryParseResult: ...


class HistoryWorkbookParser(Protocol):
    """Parses an uploaded XLSX into the same historical grid representation."""

    def __call__(
        self,
        path: str | Path,
        *,
        sheet_name: str,
        year: int,
        source_document_id: str | None = None,
    ) -> HistoryParseResult: ...
