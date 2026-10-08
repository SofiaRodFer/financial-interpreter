"""Compose local financial use cases; never called for request-scoped APIs."""

from __future__ import annotations

from functools import partial

from financial_interpreter.connectors.bradesco import BradescoPDFParser
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore

from ..modules.finance.account_alias import AccountAliasService
from ..modules.finance.bradesco_import import BradescoImportService
from ..modules.finance.category_path import resolve_manual_category_path
from ..modules.finance.classification import (
    TransactionClassificationService,
    TransactionClassificationStageService,
)
from ..modules.finance.csv_import import TransactionCSVImportService
from ..modules.finance.exclusion_rule_management import ExclusionRuleManagementService
from ..modules.finance.legacy_classification_repair import (
    LegacyManualClassificationRepairService,
)
from ..modules.finance.manual_template_management import ManualTemplateManagementService
from ..modules.finance.manual_transaction import ManualTransactionService
from ..modules.finance.rule_application import TransactionRuleApplicationService
from ..modules.finance.rule_management import ClassificationRuleManagementService
from ..modules.finance.rule_reapplication import TransactionRuleReapplicationService
from ..modules.finance.transaction_analysis import TransactionAnalysisService
from ..modules.finance.transaction_composition import TransactionCompositionService
from ..modules.finance.transaction_detail import TransactionDetailService
from ..modules.finance.transaction_health import TransactionHealthService
from ..modules.finance.transaction_lifecycle import TransactionLifecycleService
from ..modules.finance.transaction_listing import TransactionListingService
from ..modules.finance.transaction_tags import TransactionTagService


class LocalFinanceServices:
    def __init__(
        self,
        store: TransactionStore,
        category_catalog: dict,
        bradesco_parser: BradescoPDFParser,
        listing_service: TransactionListingService | None = None,
    ):
        self.transaction_listing_service = listing_service or TransactionListingService(
            store, category_catalog
        )
        self.transaction_classification_service = TransactionClassificationService(
            store,
            category_catalog,
        )
        self.transaction_classification_stage_service = (
            TransactionClassificationStageService(
                store,
                category_catalog,
            )
        )
        self.transaction_rule_application_service = TransactionRuleApplicationService(
            store
        )
        self.csv_import_service = TransactionCSVImportService(
            store,
            self.transaction_rule_application_service,
        )
        self.bradesco_import_service = BradescoImportService(
            store,
            self.transaction_rule_application_service,
            bradesco_parser,
        )
        self.transaction_rule_reapplication_service = (
            TransactionRuleReapplicationService(
                store,
                self.transaction_rule_application_service,
            )
        )
        self.classification_rule_management_service = (
            ClassificationRuleManagementService(
                store,
                category_catalog,
                self.transaction_rule_reapplication_service,
            )
        )
        self.exclusion_rule_management_service = ExclusionRuleManagementService(
            store,
            self.transaction_rule_reapplication_service,
        )
        self.transaction_lifecycle_service = TransactionLifecycleService(store)
        self.transaction_composition_service = TransactionCompositionService(store)
        self.transaction_tag_service = TransactionTagService(store)
        self.transaction_detail_service = TransactionDetailService(
            store,
            category_catalog,
            self.transaction_tag_service,
        )
        self.transaction_analysis_service = TransactionAnalysisService(store)
        self.transaction_health_service = TransactionHealthService(store)
        self.account_alias_service = AccountAliasService(store)
        self.manual_category_path = partial(
            resolve_manual_category_path,
            category_catalog,
        )

        self.manual_transaction_service = ManualTransactionService(
            store,
            self.transaction_rule_application_service,
            self.manual_category_path,
        )
        self.manual_template_service = ManualTemplateManagementService(store)

        LegacyManualClassificationRepairService(
            store, self.manual_category_path
        ).repair()
