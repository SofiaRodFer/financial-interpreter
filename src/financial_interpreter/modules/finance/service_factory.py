from __future__ import annotations

from typing import Protocol

from ..authentication import AuthenticatedPrincipal
from .account_alias import AccountAliasService
from .transaction_detail import TransactionDetailService
from .transaction_listing import TransactionListingService
from .transaction_tags import TransactionTagService


class FinanceServiceFactory(Protocol):
    """Build financial use cases for the authenticated owner per request."""

    def accounts(
        self, principal: AuthenticatedPrincipal
    ) -> list[dict[str, object]]: ...

    def transaction_listing(
        self,
        principal: AuthenticatedPrincipal,
    ) -> TransactionListingService: ...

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
