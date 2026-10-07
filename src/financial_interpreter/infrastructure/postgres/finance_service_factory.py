from __future__ import annotations

from functools import partial

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.finance.account_alias import AccountAliasService
from ...modules.finance.bradesco_import import BradescoImportService, BradescoPDFReader
from ...modules.finance.category_path import resolve_manual_category_path
from ...modules.finance.classification import (
    TransactionClassificationService,
    TransactionClassificationStageService,
)
from ...modules.finance.csv_import import TransactionCSVImportService
from ...modules.finance.exclusion_rule_management import ExclusionRuleManagementService
from ...modules.finance.historical_entries import HistoricalEntriesService
from ...modules.finance.manual_template_management import (
    ManualTemplateManagementService,
)
from ...modules.finance.manual_transaction import ManualTransactionService
from ...modules.finance.ports import (
    GoogleSheetsHistoryReader,
    GoogleSheetsTransactionGateway,
    HistoryWorkbookParser,
)
from ...modules.finance.rule_application import TransactionRuleApplicationService
from ...modules.finance.rule_management import ClassificationRuleManagementService
from ...modules.finance.rule_reapplication import TransactionRuleReapplicationService
from ...modules.finance.service_factory import FinanceServiceFactory
from ...modules.finance.sheet_export import TransactionSheetExportService
from ...modules.finance.sheet_history_import import GoogleSheetHistoryImportService
from ...modules.finance.sheet_reconciliation import (
    HistoricalSheetReconciliationService,
)
from ...modules.finance.transaction_analysis import TransactionAnalysisService
from ...modules.finance.transaction_composition import TransactionCompositionService
from ...modules.finance.transaction_detail import TransactionDetailService
from ...modules.finance.transaction_health import TransactionHealthService
from ...modules.finance.transaction_lifecycle import TransactionLifecycleService
from ...modules.finance.transaction_listing import TransactionListingService
from ...modules.finance.transaction_sync import TransactionSyncService
from ...modules.finance.transaction_tags import TransactionTagService
from ...modules.settings_management import SettingsManagementRepository
from .account_alias import PostgresAccountAliasRepository
from .bradesco_import import PostgresBradescoTransactionImportRepository
from .csv_import import PostgresCSVTransactionImportRepository
from .historical_entries import PostgresHistoricalEntriesRepository
from .manual_templates import PostgresManualTemplateRepository
from .manual_transactions import PostgresManualTransactionRepository
from .session import PostgresDatabase
from .settings_management import PostgresSettingsManagementRepository
from .sheet_history_import import PostgresHistoricalSheetImportRepository
from .transaction_analysis import PostgresTransactionAnalysisRepository
from .transaction_composition import PostgresTransactionCompositionRepository
from .transaction_decisions import PostgresTransactionDecisionRepository
from .transaction_listing import PostgresTransactionListingRepository
from .transaction_rules import PostgresTransactionRuleRepository
from .transaction_sheet_export import PostgresTransactionSheetExportRepository
from .transaction_sync import PostgresTransactionSyncRepository
from .transaction_tags import PostgresTransactionTagRepository


class PostgresFinanceServiceFactory(FinanceServiceFactory):
    """Build tenant-scoped financial use cases from a verified principal."""

    __slots__ = ("_category_catalog", "_database")

    def __init__(
        self,
        database: PostgresDatabase,
        category_catalog: dict[str, dict[str, list[str]]],
    ) -> None:
        self._database = database
        self._category_catalog = category_catalog

    def accounts(self, principal: AuthenticatedPrincipal) -> list[dict[str, object]]:
        return PostgresTransactionListingRepository(
            self._database,
            principal.owner_id,
        ).list_accounts()

    def settings_management_repository(
        self,
        principal: AuthenticatedPrincipal,
    ) -> SettingsManagementRepository:
        return PostgresSettingsManagementRepository(
            self._database,
            principal.owner_id,
        )

    def bradesco_import_service(
        self,
        principal: AuthenticatedPrincipal,
        parser: BradescoPDFReader,
    ) -> BradescoImportService:
        owner_id = principal.owner_id
        repository = PostgresBradescoTransactionImportRepository(
            self._database,
            owner_id,
        )
        rules = TransactionRuleApplicationService(
            PostgresTransactionRuleRepository(self._database, owner_id)
        )
        return BradescoImportService(repository, rules, parser)

    def transaction_listing(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionListingService:
        repository = PostgresTransactionListingRepository(
            self._database,
            principal.owner_id,
        )
        return TransactionListingService(repository, self._category_catalog)

    def transaction_health_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionHealthService:
        return TransactionHealthService(
            PostgresTransactionListingRepository(
                self._database,
                principal.owner_id,
            )
        )

    def historical_entries_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> HistoricalEntriesService:
        return HistoricalEntriesService(
            PostgresHistoricalEntriesRepository(
                self._database,
                principal.owner_id,
            )
        )

    def sheet_history_import_service(
        self,
        principal: AuthenticatedPrincipal,
        sheets: GoogleSheetsHistoryReader,
    ) -> GoogleSheetHistoryImportService:
        return GoogleSheetHistoryImportService(
            PostgresHistoricalSheetImportRepository(
                self._database,
                principal.owner_id,
            ),
            sheets,
        )

    def sheet_reconciliation_service(
        self,
        principal: AuthenticatedPrincipal,
        workbook_parser: HistoryWorkbookParser,
    ) -> HistoricalSheetReconciliationService:
        return HistoricalSheetReconciliationService(
            PostgresTransactionListingRepository(
                self._database,
                principal.owner_id,
            ),
            workbook_parser,
        )

    def sheet_export_service(
        self,
        principal: AuthenticatedPrincipal,
        sheets: GoogleSheetsTransactionGateway,
    ) -> TransactionSheetExportService:
        return TransactionSheetExportService(
            PostgresTransactionSheetExportRepository(
                self._database,
                principal.owner_id,
            ),
            sheets,
        )

    def transaction_detail(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionDetailService:
        owner_id = principal.owner_id
        repository = PostgresTransactionListingRepository(self._database, owner_id)
        tags = TransactionTagService(
            PostgresTransactionTagRepository(self._database, owner_id)
        )
        return TransactionDetailService(repository, self._category_catalog, tags)

    def account_alias_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> AccountAliasService:
        repository = PostgresAccountAliasRepository(self._database, principal.owner_id)
        return AccountAliasService(repository)

    def transaction_tag_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionTagService:
        repository = PostgresTransactionTagRepository(
            self._database, principal.owner_id
        )
        return TransactionTagService(repository)

    def classification_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionClassificationService:
        return TransactionClassificationService(
            PostgresTransactionDecisionRepository(
                self._database,
                principal.owner_id,
            ),
            self._category_catalog,
        )

    def classification_stage_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionClassificationStageService:
        return TransactionClassificationStageService(
            PostgresTransactionDecisionRepository(
                self._database,
                principal.owner_id,
            ),
            self._category_catalog,
        )

    def lifecycle_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionLifecycleService:
        return TransactionLifecycleService(
            PostgresTransactionDecisionRepository(
                self._database,
                principal.owner_id,
            )
        )

    def classification_rule_management_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ClassificationRuleManagementService:
        owner_id = principal.owner_id
        repository = PostgresTransactionRuleRepository(self._database, owner_id)
        reapplication = TransactionRuleReapplicationService(
            PostgresTransactionDecisionRepository(self._database, owner_id),
            TransactionRuleApplicationService(repository),
        )
        return ClassificationRuleManagementService(
            repository,
            self._category_catalog,
            reapplication,
        )

    def exclusion_rule_management_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ExclusionRuleManagementService:
        owner_id = principal.owner_id
        repository = PostgresTransactionRuleRepository(self._database, owner_id)
        reapplication = TransactionRuleReapplicationService(
            PostgresTransactionDecisionRepository(self._database, owner_id),
            TransactionRuleApplicationService(repository),
        )
        return ExclusionRuleManagementService(repository, reapplication)

    def transaction_composition_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionCompositionService:
        return TransactionCompositionService(
            PostgresTransactionCompositionRepository(
                self._database,
                principal.owner_id,
            )
        )

    def transaction_analysis_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionAnalysisService:
        return TransactionAnalysisService(
            PostgresTransactionAnalysisRepository(
                self._database,
                principal.owner_id,
            )
        )

    def csv_import_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionCSVImportService:
        owner_id = principal.owner_id
        return TransactionCSVImportService(
            PostgresCSVTransactionImportRepository(self._database, owner_id),
            TransactionRuleApplicationService(
                PostgresTransactionRuleRepository(self._database, owner_id)
            ),
        )

    def manual_transaction_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ManualTransactionService:
        owner_id = principal.owner_id
        return ManualTransactionService(
            PostgresManualTransactionRepository(self._database, owner_id),
            TransactionRuleApplicationService(
                PostgresTransactionRuleRepository(self._database, owner_id)
            ),
            partial(resolve_manual_category_path, self._category_catalog),
        )

    def manual_template_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> ManualTemplateManagementService:
        return ManualTemplateManagementService(
            PostgresManualTemplateRepository(self._database, principal.owner_id)
        )

    def transaction_sync_service(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionSyncService:
        owner_id = principal.owner_id
        return TransactionSyncService(
            PostgresTransactionSyncRepository(self._database, owner_id),
            TransactionRuleApplicationService(
                PostgresTransactionRuleRepository(self._database, owner_id)
            ),
        )
