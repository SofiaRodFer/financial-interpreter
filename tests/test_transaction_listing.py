from datetime import date
from decimal import Decimal
from unittest.mock import patch

from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.transaction_listing import (
    TransactionListingService,
)

CATALOG = {"Despesas variáveis": {"Alimentação": ["Supermercado"]}}
START = date(2026, 9, 1)
END = date(2026, 9, 30)


def transaction(identifier: str, description: str, **values) -> Transaction:
    return Transaction(
        id=identifier,
        source="pluggy_api",
        account_id="card",
        occurred_on=date(2026, 9, 5),
        description=description,
        amount=Decimal("-10"),
        **values,
    )


class InMemoryTransactionQueries:
    def __init__(self, items: list[Transaction], accounts=None) -> None:
        self.items = items
        self.accounts = list(accounts or [])
        self.calls: list[tuple[date | None, date | None]] = []
        self.account_reads = 0

    def list(self, start=None, end=None, *, include_replaced=False):
        self.calls.append((start, end))
        return [
            item
            for item in self.items
            if (start is None or item.occurred_on >= start)
            and (end is None or item.occurred_on <= end)
        ]

    def list_accounts(self):
        self.account_reads += 1
        return self.accounts


def test_listing_uses_full_history_hides_consolidated_and_adds_suggestions():
    known = transaction(
        "known",
        "Bistek Supermercados",
        merchant_name="Bistek",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
        classification_origin="manual",
    )
    target = transaction("target", "Bistek loja 12", merchant_name="Bistek")
    consolidated = transaction("joined", "Compra consolidada", status="consolidated")
    repository = InMemoryTransactionQueries(
        [known, target, consolidated],
        [{"account_id": "card", "alias": "Cartão principal"}],
    )
    service = TransactionListingService(repository, CATALOG)

    result = service.list_transactions(START, END)

    assert repository.calls == [(None, None), (START, END)]
    assert [item.transaction.id for item in result] == ["known", "target"]
    assert repository.account_reads == 1
    assert result[0].account_alias == "Cartão principal"
    assert result[0].account_exists is True
    assert result[0].smart_suggestions == []
    assert result[1].smart_suggestions[0]["transaction_subcategory"] == "Supermercado"


def test_listing_can_skip_history_query_and_suggestion_calculation():
    target = transaction("target", "Bistek loja 12", merchant_name="Bistek")
    repository = InMemoryTransactionQueries([target])
    service = TransactionListingService(repository, CATALOG)

    with patch(
        "financial_interpreter.modules.finance.transaction_listing.suggest_categories"
    ) as suggest:
        result = service.list_transactions(START, END, include_suggestions=False)

    suggest.assert_not_called()
    assert repository.calls == [(START, END)]
    assert result[0].smart_suggestions == []
    assert result[0].account_exists is False


def test_listing_distinguishes_account_without_alias_from_missing_account():
    target = transaction("target", "Bistek loja 12")
    repository = InMemoryTransactionQueries(
        [target],
        [{"account_id": "card", "alias": None}],
    )
    service = TransactionListingService(repository, CATALOG)

    result = service.list_transactions(START, END, include_suggestions=False)

    assert result[0].account_exists is True
    assert result[0].account_alias is None
