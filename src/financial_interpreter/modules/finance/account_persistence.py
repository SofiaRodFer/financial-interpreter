from __future__ import annotations

from typing import Any, Protocol

from financial_interpreter.modules.finance.domain import Transaction


class AccountPersistenceRepository(Protocol):
    def list_accounts(self) -> list[dict[str, Any]]: ...

    def save_account(self, account: dict[str, Any]) -> None: ...


def persist_transaction_accounts(
    repository: AccountPersistenceRepository,
    transactions: list[Transaction],
) -> None:
    known = {str(item["account_id"]) for item in repository.list_accounts()}
    for transaction in transactions:
        if transaction.account_id in known:
            continue
        repository.save_account(
            {
                "account_id": transaction.account_id,
                "source": transaction.source,
                "api_name": transaction.account_id,
                "currency": transaction.currency,
            }
        )
        known.add(transaction.account_id)
