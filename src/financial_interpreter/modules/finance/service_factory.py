from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from ..settings_management import SettingsManagementRepository
from .account_alias import AccountAliasService
from .bradesco_import import BradescoImportService, BradescoPDFReader
from .classification import (
    TransactionClassificationService,
    TransactionClassificationStageService,
)
from .csv_import import TransactionCSVImportService
from .exclusion_rule_management import ExclusionRuleManagementService
from .historical_entries import HistoricalEntriesService
from .manual_template_management import ManualTemplateManagementService
from .manual_transaction import ManualTransactionService
from .ports import (
    GoogleSheetsHistoryReader,
    GoogleSheetsTransactionGateway,
    HistoryWorkbookParser,
)
from .rule_management import ClassificationRuleManagementService
from .sheet_export import TransactionSheetExportService
from .sheet_history_import import GoogleSheetHistoryImportService
from .sheet_reconciliation import HistoricalSheetReconciliationService
from .transaction_analysis import TransactionAnalysisService
from .transaction_composition import TransactionCompositionService
from .transaction_detail import TransactionDetailService
from .transaction_health import TransactionHealthService
from .transaction_lifecycle import TransactionLifecycleService
from .transaction_listing import TransactionListingService
from .transaction_sync import TransactionSyncService
from .transaction_tags import TransactionTagService


class FinanceServiceFactory(Protocol):
    """Build financial use cases for the authenticated owner per request."""

    def accounts(
        self, principal: AuthenticatedPrincipal
    ) -> list[dict[str, object]]: ...

    def settings_management_repository(
        self, principal: AuthenticatedPrincipal
    ) -> SettingsManagementRepository: ...

    def bradesco_import_service(
        self,
        principal: AuthenticatedPrincipal,
        parser: BradescoPDFReader,
    ) -> BradescoImportService: ...

    def transaction_listing(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionListingService: ...

    def transaction_health_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionHealthService: ...

    def historical_entries_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> HistoricalEntriesService: ...

    def sheet_history_import_service(
        self,
        principal: AuthenticatedPrincipal,
        sheets: GoogleSheetsHistoryReader,
    ) -> GoogleSheetHistoryImportService: ...

    def sheet_reconciliation_service(
        self,
        principal: AuthenticatedPrincipal,
        workbook_parser: HistoryWorkbookParser,
    ) -> HistoricalSheetReconciliationService: ...

    def sheet_export_service(
        self,
        principal: AuthenticatedPrincipal,
        sheets: GoogleSheetsTransactionGateway,
    ) -> TransactionSheetExportService: ...

    def transaction_detail(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionDetailService: ...

    def account_alias_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> AccountAliasService: ...

    def transaction_tag_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionTagService: ...

    def classification_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionClassificationService: ...

    def classification_stage_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionClassificationStageService: ...

    def lifecycle_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionLifecycleService: ...

    def classification_rule_management_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ClassificationRuleManagementService: ...

    def exclusion_rule_management_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ExclusionRuleManagementService: ...

    def transaction_composition_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionCompositionService: ...

    def transaction_analysis_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionAnalysisService: ...

    def csv_import_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionCSVImportService: ...

    def manual_transaction_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ManualTransactionService: ...

    def manual_template_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ManualTemplateManagementService: ...

    def transaction_sync_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionSyncService: ...
