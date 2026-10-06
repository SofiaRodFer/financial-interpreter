from __future__ import annotations

from typing import Any, Protocol


class AccountAliasRepository(Protocol):
    def set_account_alias(self, account_id: str, alias: str | None) -> None: ...

    def get_account(self, account_id: str) -> dict[str, Any] | None: ...


class AccountAliasService:
    """Updates an account's display alias and returns its persisted view."""

    def __init__(self, repository: AccountAliasRepository) -> None:
        self.repository = repository

    def update(self, account_id: str, alias: str | None) -> dict[str, Any]:
        self.repository.set_account_alias(account_id, alias)
        return self.repository.get_account(account_id) or {
            "account_id": account_id,
            "alias": alias,
        }
