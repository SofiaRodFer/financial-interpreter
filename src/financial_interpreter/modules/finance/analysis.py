"""Métricas e recortes para a tela de análise financeira."""

from __future__ import annotations

import json
from bisect import bisect_right
from calendar import monthrange
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from financial_interpreter.modules.finance.domain import (
    Transaction,
    money,
    normalize_description,
)

from .investment_activity import classify_investment_activity, monthly_investment_activity

AUTO_TRANSFER = "AUTOTRANSFERENCIA"
NO_CATEGORY = "Sem categoria"
REVENUE_CATEGORY = "Receitas"
INVESTMENT_CATEGORY = "Investimentos"


def _money(value: Decimal) -> str:
    return str(money(value))


def _share(value: Decimal, total: Decimal) -> float:
    if not total:
        return 0.0
    return round(float(value / total * Decimal("100")), 2)


def _snapshot_raw(snapshot: dict[str, Any]) -> dict[str, Any]:
    raw = snapshot.get("raw_json", snapshot.get("raw", {}))
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
    return raw if isinstance(raw, dict) else {}


def _is_account_reported_balance(snapshot: dict[str, Any]) -> bool:
    return _snapshot_raw(snapshot).get("snapshot_kind") == "account_reported_balance"


def _account_reported_balances_at(
    snapshots: Iterable[dict[str, Any]], end: date
) -> dict[str, Any]:
    """Returns Pluggy account summaries separately to prevent double counting."""
    latest: dict[str, dict[str, Any]] = {}
    for snapshot in snapshots:
        if not _is_account_reported_balance(snapshot):
            continue
        captured_raw = str(snapshot.get("captured_on") or "")
        try:
            if date.fromisoformat(captured_raw) > end:
                continue
        except ValueError:
            continue
        investment_id = str(snapshot.get("investment_id") or "")
        previous = latest.get(investment_id)
        if investment_id and (previous is None or str(previous.get("captured_on")) < captured_raw):
            latest[investment_id] = snapshot

    positions: list[dict[str, Any]] = []
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    for snapshot in latest.values():
        try:
            balance = Decimal(str(snapshot.get("balance") or "0"))
        except (ArithmeticError, ValueError):
            continue
        status = str(snapshot.get("investment_status") or "").upper()
        if balance <= 0 or status in {"TOTAL_WITHDRAWAL", "WITHDRAWN", "REDEEMED", "CLOSED"}:
            continue
        raw = _snapshot_raw(snapshot)
        currency = str(snapshot.get("currency") or "BRL").upper()
        totals[currency] += balance
        positions.append(
            {
                "id": str(snapshot.get("investment_id")),
                "name": str(snapshot.get("name") or "Saldo de investimento"),
                "type": str(snapshot.get("type") or "ACCOUNT_BALANCE"),
                "subtype": snapshot.get("subtype"),
                "reported_kind": raw.get("reported_kind"),
                "account_name": raw.get("account_name"),
                "institution": snapshot.get("institution"),
                "balance": _money(balance),
                "currency": currency,
            }
        )
    return {
        "balance": _money(totals.get("BRL", Decimal(0))),
        "balances_by_currency": [
            {"currency": currency, "balance": _money(value)}
            for currency, value in sorted(totals.items())
        ],
        "position_count": len(positions),
        "snapshot_date": max(
            (str(snapshot.get("captured_on")) for snapshot in latest.values()),
            default=None,
        ),
        "available": bool(positions),
        "positions": sorted(
            positions,
            key=lambda item: Decimal(item["balance"]),
            reverse=True,
        ),
    }


def _category_value(transaction: Transaction, level: str) -> str:
    value = getattr(transaction, level, None)
    if value:
        return str(value)
    if level == "transaction_category" and transaction.category:
        if normalize_description(transaction.category) != AUTO_TRANSFER:
            return str(transaction.category)
    if level == "transaction_subcategory" and transaction.category:
        if normalize_description(transaction.category) != AUTO_TRANSFER:
            return str(transaction.category)
    return NO_CATEGORY


def _rank(
    transactions: Iterable[Transaction],
    level: str,
    total_expenses: Decimal,
) -> list[dict[str, Any]]:
    grouped: dict[str, tuple[Decimal, int]] = defaultdict(lambda: (Decimal("0"), 0))
    for transaction in transactions:
        if transaction.amount >= 0:
            continue
        name = _category_value(transaction, level)
        amount, count = grouped[name]
        grouped[name] = (amount + abs(transaction.amount), count + 1)
    return [
        {
            "name": name,
            "amount": _money(amount),
            "count": count,
            "share": _share(amount, total_expenses),
        }
        for name, (amount, count) in sorted(
            grouped.items(), key=lambda item: (-item[1][0], item[0].casefold())
        )
    ]


def _rank_by_amount(
    transactions: Iterable[Transaction],
    level: str,
    *,
    predicate: Any,
    absolute: bool = False,
) -> list[dict[str, Any]]:
    grouped: dict[str, tuple[Decimal, int]] = defaultdict(lambda: (Decimal("0"), 0))
    for transaction in transactions:
        if not predicate(transaction):
            continue
        name = _category_value(transaction, level)
        amount, count = grouped[name]
        grouped[name] = (amount + (abs(transaction.amount) if absolute else transaction.amount), count + 1)
    total = sum((amount for amount, _count in grouped.values()), Decimal("0"))
    return [
        {
            "name": name,
            "amount": _money(amount),
            "count": count,
            "share": _share(amount, total),
        }
        for name, (amount, count) in sorted(
            grouped.items(), key=lambda item: (-item[1][0], item[0].casefold())
        )
    ]


def _is_investment(transaction: Transaction) -> bool:
    return transaction.expense_category == INVESTMENT_CATEGORY


def _is_revenue(transaction: Transaction) -> bool:
    return transaction.amount > 0 and transaction.expense_category == REVENUE_CATEGORY


def _path(transaction: Transaction) -> str:
    values = [
        transaction.expense_category,
        transaction.transaction_category,
        transaction.transaction_subcategory,
    ]
    return " › ".join(value for value in values if value) or NO_CATEGORY


def _eligible(transaction: Transaction) -> bool:
    return (
        not transaction.excluded
        and transaction.status not in {"consolidated", "split", "replaced"}
        and transaction.superseded_by is None
        and normalize_description(transaction.category or "") != AUTO_TRANSFER
    )


def _timeline(transactions: Iterable[Transaction]) -> list[dict[str, str]]:
    grouped: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {
            "expenses": Decimal("0"),
            "income": Decimal("0"),
            "revenue": Decimal("0"),
            "investment_contributions": Decimal("0"),
        }
    )
    for transaction in transactions:
        bucket = grouped[transaction.occurred_on.strftime("%Y-%m")]
        if transaction.amount < 0:
            if _is_investment(transaction):
                bucket["investment_contributions"] += abs(transaction.amount)
            else:
                bucket["expenses"] += abs(transaction.amount)
        elif transaction.amount > 0:
            bucket["income"] += transaction.amount
            if _is_revenue(transaction):
                bucket["revenue"] += transaction.amount
    return [
        {
            "period": period,
            "expenses": _money(values["expenses"]),
            "income": _money(values["income"]),
            "revenue": _money(values["revenue"]),
            "investment_contributions": _money(values["investment_contributions"]),
            "net": _money(values["income"] - values["expenses"] - values["investment_contributions"]),
        }
        for period, values in sorted(grouped.items())
    ]


def _portfolio_at(snapshots: Iterable[dict[str, Any]], end: date) -> dict[str, Any]:
    """Soma somente posições ativas da última fotografia de cada ativo."""
    latest: dict[str, dict[str, Any]] = {}
    for snapshot in snapshots:
        captured_raw = str(snapshot.get("captured_on") or "")
        try:
            captured_on = date.fromisoformat(captured_raw)
        except ValueError:
            continue
        if captured_on > end:
            continue
        investment_id = str(snapshot.get("investment_id") or "")
        if not investment_id:
            continue
        previous = latest.get(investment_id)
        if previous is None or str(previous.get("captured_on")) < captured_raw:
            latest[investment_id] = snapshot
    balance = Decimal("0")
    profit = Decimal("0")
    withdrawal = Decimal("0")
    allocations: dict[str, tuple[Decimal, int]] = defaultdict(lambda: (Decimal("0"), 0))
    positions: list[dict[str, Any]] = []
    maturities: list[dict[str, Any]] = []
    active_snapshots: list[dict[str, Any]] = []
    for snapshot in latest.values():
        if _is_account_reported_balance(snapshot):
            continue
        try:
            position_balance = Decimal(str(snapshot.get("balance") or "0"))
        except (ArithmeticError, ValueError):
            continue
        status = str(snapshot.get("investment_status") or "").upper()
        if position_balance <= 0 or status in {"TOTAL_WITHDRAWAL", "WITHDRAWN", "REDEEMED", "CLOSED"}:
            continue
        active_snapshots.append(snapshot)
        balance += position_balance
        for source, target in (("amount_profit", "profit"), ("amount_withdrawal", "withdrawal")):
            try:
                value = Decimal(str(snapshot.get(source) or "0"))
            except (ArithmeticError, ValueError):
                value = Decimal("0")
            if target == "profit":
                profit += value
            else:
                # Algumas instituições retornam um valor de resgate ligeiramente
                # maior que o saldo da posição. Não deixamos esse campo superar
                # o patrimônio efetivamente apresentado no mesmo snapshot.
                withdrawal += max(Decimal("0"), min(value, position_balance))
        investment_type = str(snapshot.get("type") or "OTHER")
        allocation_amount, allocation_count = allocations[investment_type]
        allocations[investment_type] = (allocation_amount + position_balance, allocation_count + 1)
        position = {
            "id": str(snapshot.get("investment_id")),
            "name": str(snapshot.get("name") or "Investimento sem nome"),
            "type": investment_type,
            "subtype": snapshot.get("subtype"),
            "institution": snapshot.get("institution"),
            "balance": _money(position_balance),
            "profit": str(snapshot.get("amount_profit") or ""),
            "due_date": snapshot.get("due_date"),
            "grace_period_date": snapshot.get("grace_period_date"),
            "issuer": snapshot.get("issuer"),
            "rate": snapshot.get("rate"),
            "rate_type": snapshot.get("rate_type"),
            "fixed_annual_rate": snapshot.get("fixed_annual_rate"),
            "status": snapshot.get("investment_status"),
        }
        positions.append(position)
        due_date = None
        if position["due_date"]:
            try:
                due_date = date.fromisoformat(str(position["due_date"])[:10])
            except ValueError:
                pass
        if investment_type == "FIXED_INCOME" and due_date and due_date >= end:
            maturities.append(position)
    snapshot_date = max((str(item.get("captured_on")) for item in active_snapshots), default=None)
    return {
        "balance": _money(balance),
        "profit": _money(profit),
        "withdrawal_available": _money(withdrawal),
        "asset_count": len(active_snapshots),
        "snapshot_date": snapshot_date,
        "available": bool(active_snapshots),
        "allocation": [
            {"name": name, "amount": _money(amount), "count": count, "share": _share(amount, balance)}
            for name, (amount, count) in sorted(allocations.items(), key=lambda item: (-item[1][0], item[0]))
        ],
        "positions": sorted(positions, key=lambda item: Decimal(item["balance"]), reverse=True),
        "maturities": sorted(maturities, key=lambda item: str(item["due_date"])),
    }


def _snapshot_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _investment_timing_matches(
    transactions: Iterable[Transaction], snapshots_by_day: dict[date, list[dict[str, Any]]],
) -> list[tuple[date, date, Decimal]]:
    """Match unique contributions and securities by connection, purchase date and principal."""
    cash_counts: dict[tuple[str, date, Decimal], int] = defaultdict(int)
    for item in transactions:
        activity = classify_investment_activity(item)
        if item.source != "pluggy_api" or activity != ("contributions", "Renda fixa"):
            continue
        nested = item.raw.get("raw")
        item_id = item.raw.get("item_id")
        if not item_id and isinstance(nested, dict):
            item_id = nested.get("item_id")
        if item_id:
            cash_counts[(str(item_id), item.occurred_on, -item.amount)] += 1

    observations: dict[tuple[str, date, Decimal], list[date]] = defaultdict(list)
    seen: set[str] = set()
    for captured_on, snapshots in sorted(snapshots_by_day.items()):
        for snapshot in snapshots:
            investment_id = str(snapshot.get("investment_id") or "")
            if not investment_id or investment_id in seen:
                continue
            seen.add(investment_id)
            if snapshot.get("type") != "FIXED_INCOME":
                continue
            purchase_day = _snapshot_day(_snapshot_raw(snapshot).get("purchaseDate"))
            try:
                principal = Decimal(str(snapshot.get("amount_original") or "0"))
                balance = Decimal(str(snapshot.get("balance") or "0"))
            except ArithmeticError:
                continue
            item_id = snapshot.get("item_id")
            if (
                item_id and purchase_day and principal.is_finite() and principal > 0
                and balance.is_finite() and balance > 0
            ):
                observations[(str(item_id), purchase_day, money(principal))].append(captured_on)
    return [
        (purchase_day, captured[0], amount)
        for (item_id, purchase_day, amount), captured in observations.items()
        if cash_counts[(item_id, purchase_day, amount)] == 1
        and len(captured) == 1 and purchase_day < captured[0]
    ]


def _monthly_portfolio_reconciliation(
    activity: list[dict[str, str]], transactions: list[Transaction],
    snapshots: list[dict[str, Any]], start: date, end: date,
) -> list[dict[str, Any]]:
    """Compare observed BRL positions only when both cutoff dates were captured."""
    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for snapshot in snapshots:
        captured_on = _snapshot_day(snapshot.get("captured_on"))
        if captured_on and snapshot.get("currency", "BRL") == "BRL" and not _is_account_reported_balance(snapshot):
            by_day[captured_on].append(snapshot)
    dates = sorted(by_day)
    matches = _investment_timing_matches(transactions, by_day)

    def pending(cutoff: date) -> Decimal:
        return sum((amount for purchase, captured, amount in matches if purchase <= cutoff < captured), Decimal("0"))

    opening = start - timedelta(days=1) if start > date.min else None
    rows = []
    for flow in activity:
        first = date.fromisoformat(flow["period"] + "-01")
        cutoff = min(end, first.replace(day=monthrange(first.year, first.month)[1]))
        prior_index = bisect_right(dates, cutoff) - 1
        observed = dates[prior_index] if prior_index >= 0 and dates[prior_index] >= first else None
        observed_balance = _portfolio_at(by_day[observed], observed)["balance"] if observed else None
        change = adjustment = remainder = None
        if observed == cutoff and opening in by_day:
            opening_items = {s.get("item_id") for s in by_day[opening]}
            closing_items = {s.get("item_id") for s in by_day[cutoff]}
            same_scope = None not in opening_items and "" not in opening_items and opening_items == closing_items
            if same_scope:
                opening_balance = _portfolio_at(by_day[opening], opening)["balance"]
                change = Decimal(observed_balance) - Decimal(opening_balance)
                adjustment = pending(opening) - pending(cutoff)
                remainder = change - Decimal(flow["net_contributions"]) - adjustment
        rows.append({
            "period": flow["period"],
            "cutoff": cutoff.isoformat(),
            "observed_on": observed.isoformat() if observed else None,
            "observed_balance": observed_balance,
            "net_contributions": flow["net_contributions"],
            "portfolio_change": _money(change) if change is not None else None,
            "timing_adjustment": _money(adjustment) if adjustment is not None else None,
            "unreconciled_change": _money(remainder) if remainder is not None else None,
        })
        opening = cutoff
    return rows


def _snapshot(transactions: Iterable[Transaction], start: date, end: date) -> dict[str, Any]:
    transactions = list(transactions)
    items = [transaction for transaction in transactions if _eligible(transaction)]
    investment_months = monthly_investment_activity(transactions, start, end)
    investment_totals = {
        key: sum((Decimal(row[key]) for row in investment_months), Decimal("0"))
        for key in ("contributions", "withdrawals", "proceeds", "net_contributions")
    }
    expenses = sum(
        (abs(item.amount) for item in items if item.amount < 0), Decimal("0")
    )
    consumption_expenses = sum(
        (abs(item.amount) for item in items if item.amount < 0 and not _is_investment(item)),
        Decimal("0"),
    )
    income = sum((item.amount for item in items if item.amount > 0), Decimal("0"))
    revenue = sum((item.amount for item in items if _is_revenue(item)), Decimal("0"))
    investment_withdrawals = sum(
        (item.amount for item in items if item.amount > 0 and _is_investment(item)),
        Decimal("0"),
    )
    days = max(1, (end - start).days + 1)
    months = Decimal(days) / Decimal("30")
    fixed = sum(
        (
            abs(item.amount)
            for item in items
            if item.amount < 0 and item.expense_category == "Despesas fixas"
        ),
        Decimal("0"),
    )
    monthly_expenses = consumption_expenses / months
    monthly_income = income / months
    offenders = sorted(
        (item for item in items if item.amount < 0),
        key=lambda item: (-abs(item.amount), item.occurred_on, item.id),
    )[:10]
    return {
        "period": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": days,
        },
        "summary": {
            "transaction_count": len(items),
            "expense_count": sum(item.amount < 0 for item in items),
            "income_count": sum(item.amount > 0 for item in items),
            "expense_total": _money(expenses),
            "consumption_expense_total": _money(consumption_expenses),
            "income_total": _money(income),
            "net_total": _money(income - expenses),
            "average_daily_expense": _money(expenses / Decimal(days)),
            "classified_expense_total": _money(
                sum(
                    (
                        abs(item.amount)
                        for item in items
                        if item.amount < 0
                        and item.expense_category
                        and item.transaction_category
                        and item.transaction_subcategory
                    ),
                    Decimal("0"),
                )
            ),
        },
        "planning": {
            "monthly_expense_run_rate": _money(monthly_expenses),
            "monthly_income_run_rate": _money(monthly_income),
            "fixed_expenses": _money(fixed / months),
            "forecast_expenses": _money(monthly_expenses),
            "forecast_income": _money(monthly_income),
            "forecast_balance": _money(monthly_income - monthly_expenses),
            "available_after_fixed": _money(monthly_income - fixed / months),
            "income_available": bool(income),
        },
        "revenue": {
            "total": _money(revenue),
            "unclassified_income": _money(income - revenue - investment_withdrawals),
            "count": sum(_is_revenue(item) for item in items),
            "rankings": {
                "subcategory": _rank_by_amount(items, "transaction_subcategory", predicate=_is_revenue),
            },
        },
        "investments": {
            **{key: _money(value) for key, value in investment_totals.items()},
            "monthly_activity": investment_months,
            "count": sum(_is_investment(item) for item in items),
            "rankings": {
                "subcategory": _rank_by_amount(
                    items,
                    "transaction_subcategory",
                    predicate=lambda item: item.amount < 0 and _is_investment(item),
                    absolute=True,
                ),
            },
        },
        "rankings": {
            "expense_category": _rank(items, "expense_category", expenses),
            "transaction_category": _rank(items, "transaction_category", expenses),
            "subcategory": _rank(items, "transaction_subcategory", expenses),
        },
        "offending_transactions": [
            {
                "id": item.id,
                "date": item.occurred_on.isoformat(),
                "description": item.description,
                "amount": _money(abs(item.amount)),
                "account_id": item.account_id,
                "source": item.source,
                "category_path": _path(item),
            }
            for item in offenders
        ],
        "timeline": _timeline(items),
    }


def analyze_periods(
    transactions: Iterable[Transaction],
    *,
    start: date,
    end: date,
    compare_start: date | None = None,
    compare_end: date | None = None,
    investment_snapshots: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Calcula a visão atual e, opcionalmente, um período de comparação."""
    if start > end:
        raise ValueError("O início do período não pode ser depois do fim")
    if (compare_start is None) != (compare_end is None):
        raise ValueError("Informe início e fim do período de comparação")
    items = list(transactions)
    snapshots = list(investment_snapshots or [])
    current = _snapshot(
        (item for item in items if start <= item.occurred_on <= end), start, end
    )
    comparison = None
    if compare_start is not None and compare_end is not None:
        if compare_start > compare_end:
            raise ValueError("O início da comparação não pode ser depois do fim")
        comparison = _snapshot(
            (
                item
                for item in items
                if compare_start <= item.occurred_on <= compare_end
            ),
            compare_start,
            compare_end,
        )
    current_portfolio = _portfolio_at(snapshots, end)
    current["investments"]["portfolio"] = current_portfolio
    current["investments"]["portfolio_reconciliation"] = _monthly_portfolio_reconciliation(
        current["investments"]["monthly_activity"], items, snapshots, start, end,
    )
    current["investments"]["account_reported_balances"] = _account_reported_balances_at(
        snapshots, end
    )
    if comparison is not None and compare_end is not None:
        comparison_portfolio = _portfolio_at(snapshots, compare_end)
        comparison["investments"]["portfolio"] = comparison_portfolio
        comparison["investments"]["account_reported_balances"] = _account_reported_balances_at(
            snapshots, compare_end
        )
        if current_portfolio["available"] and comparison_portfolio["available"]:
            current["investments"]["portfolio_change"] = _money(
                Decimal(current_portfolio["balance"]) - Decimal(comparison_portfolio["balance"])
            )
        else:
            current["investments"]["portfolio_change"] = None
    else:
        current["investments"]["portfolio_change"] = None
    return {"current": current, "comparison": comparison}
