from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from financial_interpreter.modules.finance.domain import Transaction


class LegacyManualClassificationRepairRepository(Protocol):
    def list(self, *, include_replaced: bool = False) -> list[Transaction]: ...

    def upsert(self, transaction: Transaction, *, preserve_local: bool = True) -> None: ...


ManualCategoryPathResolver = Callable[[str | None], tuple[str, str, str] | None]


class LegacyManualClassificationRepairService:
    """Completes old manual entries that stored only a category leaf label."""

    def __init__(
        self,
        repository: LegacyManualClassificationRepairRepository,
        resolve_category_path: ManualCategoryPathResolver,
    ) -> None:
        self.repository = repository
        self.resolve_category_path = resolve_category_path

    def repair(self) -> int:
        changed = 0
        for transaction in self.repository.list(include_replaced=True):
            if (
                transaction.source != "manual"
                or not transaction.category
                or (
                    transaction.expense_category
                    and transaction.transaction_category
                    and transaction.transaction_subcategory
                )
            ):
                continue
            path = self.resolve_category_path(transaction.category)
            if path is None:
                continue
            self.repository.upsert(
                replace(
                    transaction,
                    category=path[2],
                    expense_category=path[0],
                    transaction_category=path[1],
                    transaction_subcategory=path[2],
                    classification_origin="manual",
                ),
                preserve_local=False,
            )
            changed += 1
        return changed
