from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Literal, NamedTuple

from .domain import Transaction


_CONTRIBUTION_CATEGORIES = {
    "APLICACAO RDB": "Renda fixa",
    "APLICACAO EM RDB": "Renda fixa",
    "APLICACAO CDB": "Renda fixa",
    "APLICACAO EM CDB": "Renda fixa",
    "APLICACAO EM LCI": "Renda fixa",
    "APORTE NA CARTEIRA COFRINHO": "Reserva Emergencial",
    "COMPRA DE RENDA VARIAVEL": "Ações",
    "VALOR TRANSFERIDO PARA INVESTIMENTOS": "Outros",
}
_WITHDRAWAL_CATEGORIES = {
    "RESGATE RDB": "Renda fixa",
    "RESGATE CDB": "Renda fixa",
    "RESGATE NA CARTEIRA COFRINHO": "Reserva Emergencial",
}
_CATEGORIES = frozenset(_CONTRIBUTION_CATEGORIES.values())


class InvestmentActivity(NamedTuple):
    kind: Literal["contributions", "withdrawals", "proceeds"]
    category: str


def classify_investment_activity(item: Transaction) -> InvestmentActivity | None:
    if (
        not item.amount or item.currency != "BRL" or item.superseded_by
        or item.source_deleted_at or item.status in {"consolidated", "split", "replaced"}
    ):
        return None
    name = item.normalized_description
    if name == "PIX SAQUE TROCO":
        return None
    kind = "contributions" if item.amount < 0 else "withdrawals"
    if item.expense_category == "Investimentos":
        category = item.transaction_subcategory
        if category and category in _CATEGORIES:
            return InvestmentActivity(kind, category)
    if item.amount > 0:
        if name == "VALOR RECEBIDO DE INVESTIMENTOS" and item.excluded:
            return InvestmentActivity("withdrawals", "Renda fixa")
        if not item.excluded and item.expense_category == "Receitas" and item.transaction_subcategory == "Proventos/Investim.":
            return InvestmentActivity("proceeds", "")
    categories = _CONTRIBUTION_CATEGORIES if item.amount < 0 else _WITHDRAWAL_CATEGORIES
    category = categories.get(name)
    return InvestmentActivity(kind, category) if category else None


def monthly_investment_activity(
    transactions: Iterable[Transaction], start: date, end: date,
) -> list[dict[str, str]]:
    months: dict[str, dict[str, Decimal]] = {}
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months[f"{year:04d}-{month:02d}"] = dict.fromkeys(
            ("contributions", "withdrawals", "proceeds"), Decimal("0.00"),
        )
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    for item in transactions:
        if start <= item.occurred_on <= end and (activity := classify_investment_activity(item)):
            months[item.occurred_on.strftime("%Y-%m")][activity.kind] += abs(item.amount)
    rows = []
    accumulated = Decimal("0.00")
    for period, amounts in months.items():
        net = amounts["contributions"] - amounts["withdrawals"]
        accumulated += net
        rows.append({
            "period": period,
            **{key: str(value) for key, value in amounts.items()},
            "net_contributions": str(net),
            "cumulative_net_contributions": str(accumulated),
        })
    return rows
