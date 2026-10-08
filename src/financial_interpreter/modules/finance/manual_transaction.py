from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Protocol

from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.normalization import normalize_transaction

from .account_persistence import persist_transaction_accounts
from .ports import ManualTransactionRepository
from .rule_application import TransactionRuleApplicationService

CategoryPath = tuple[str, str, str]


class ManualCategoryPathResolver(Protocol):
    def __call__(self, value: str | None) -> CategoryPath | None: ...


class ManualTransactionValidationError(ValueError):
    pass


class ManualTransactionService:
    """Validates, classifies, and stores transactions entered by the user."""

    def __init__(
        self,
        repository: ManualTransactionRepository,
        rule_application: TransactionRuleApplicationService,
        category_path: ManualCategoryPathResolver,
    ) -> None:
        self.repository = repository
        self.rule_application = rule_application
        self.category_path = category_path

    def create(
        self,
        *,
        occurred_on: date,
        description: str,
        amount: str,
        direction: str,
        account_id: str,
        category: str | None,
    ) -> Transaction:
        normalized_description = description.strip()
        normalized_account_id = account_id.strip() or "manual"
        normalized_direction = direction.strip().lower()
        normalized_category = category.strip() if category and category.strip() else None
        if not normalized_description:
            raise ManualTransactionValidationError("Informe uma descrição")
        if normalized_direction not in {"debit", "credit"}:
            raise ManualTransactionValidationError("Tipo de lançamento inválido")

        path = self.category_path(normalized_category)
        if normalized_category and path is None:
            raise ManualTransactionValidationError("Categoria manual inválida")
        try:
            transaction = normalize_transaction(
                {
                    "date": occurred_on.isoformat(),
                    "description": normalized_description,
                    "amount": amount,
                    "direction": normalized_direction,
                    "account_id": normalized_account_id,
                    "category": normalized_category,
                    "kind": "manual",
                },
                source="manual",
                account_id=normalized_account_id,
            )
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise ManualTransactionValidationError(f"Valor inválido: {exc}") from exc

        if path:
            transaction = replace(
                transaction,
                source_category=None,
                category=path[2],
                expense_category=path[0],
                transaction_category=path[1],
                transaction_subcategory=path[2],
                classification_origin="manual",
            )
        transaction = self.rule_application.apply([transaction])[0]
        persist_transaction_accounts(self.repository, [transaction])
        self.repository.upsert(transaction)
        return transaction
