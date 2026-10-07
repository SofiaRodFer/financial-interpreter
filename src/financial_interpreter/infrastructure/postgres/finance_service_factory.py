from __future__ import annotations

from ...modules.authentication import AuthenticatedPrincipal
from ...modules.finance.account_alias import AccountAliasService
from ...modules.finance.classification import (
    TransactionClassificationService,
    TransactionClassificationStageService,
)
from ...modules.finance.service_factory import FinanceServiceFactory
from ...modules.finance.transaction_detail import TransactionDetailService
from ...modules.finance.transaction_lifecycle import TransactionLifecycleService
from ...modules.finance.transaction_listing import TransactionListingService
from ...modules.finance.transaction_tags import TransactionTagService
from .account_alias import PostgresAccountAliasRepository
from .session import PostgresDatabase
from .transaction_decisions import PostgresTransactionDecisionRepository
from .transaction_listing import PostgresTransactionListingRepository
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

    def transaction_listing(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionListingService:
        repository = PostgresTransactionListingRepository(
            self._database,
            principal.owner_id,
        )
        return TransactionListingService(repository, self._category_catalog)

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
