"""Conciliação entre valores mensais da planilha e transações canônicas.

O reconciliador é deliberadamente somente leitura. Ele tenta provar que uma
célula agregada pode ser explicada por transações da fonte Pluggy, mas nunca
classifica nem altera lançamentos automaticamente.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from financial_interpreter.connectors.sheet_history import (
    HistoricalEntry,
    HistoryParseResult,
)
from financial_interpreter.modules.finance.domain import (
    Transaction,
    money,
    normalize_description,
)


@dataclass(frozen=True)
class _CellGroup:
    source_cell: str
    period: str
    expense_category: str
    transaction_category: str
    transaction_subcategory: str
    amount: Decimal
    components: tuple[Decimal, ...]
    formula: str | None

    @property
    def category_path(self) -> str:
        return (
            f"{self.expense_category} › {self.transaction_category} › "
            f"{self.transaction_subcategory}"
        )


def _group_entries(entries: Iterable[HistoricalEntry]) -> list[_CellGroup]:
    grouped: dict[tuple[str, str, str, str, str], list[HistoricalEntry]] = {}
    for entry in entries:
        key = (
            entry.source_cell,
            entry.period,
            entry.expense_category,
            entry.transaction_category,
            entry.transaction_subcategory,
        )
        grouped.setdefault(key, []).append(entry)
    result: list[_CellGroup] = []
    for key, items in grouped.items():
        ordered = sorted(items, key=lambda item: item.component_index)
        effective = money(abs(ordered[0].effective_cell_value))
        result.append(
            _CellGroup(
                source_cell=key[0],
                period=key[1],
                expense_category=key[2],
                transaction_category=key[3],
                transaction_subcategory=key[4],
                amount=effective,
                components=tuple(money(abs(item.amount)) for item in ordered),
                formula=ordered[0].formula,
            )
        )
    return sorted(result, key=lambda item: (item.period, item.source_cell))


def _eligible(transaction: Transaction, source: str) -> bool:
    if transaction.source != source or transaction.amount >= 0:
        return False
    if transaction.excluded or transaction.superseded_by:
        return False
    if transaction.status in {"consolidated", "split", "replaced", "excluded"}:
        return False
    return normalize_description(transaction.category or "") != "AUTOTRANSFERENCIA"


def _compatible(transaction: Transaction, cell: _CellGroup) -> bool:
    expected = (
        cell.expense_category,
        cell.transaction_category,
        cell.transaction_subcategory,
    )
    actual = (
        transaction.expense_category,
        transaction.transaction_category,
        transaction.transaction_subcategory,
    )
    return all(not value or value == expected[index] for index, value in enumerate(actual))


def _classification_score(transaction: Transaction, cell: _CellGroup) -> int:
    expected = (
        cell.expense_category,
        cell.transaction_category,
        cell.transaction_subcategory,
    )
    actual = (
        transaction.expense_category,
        transaction.transaction_category,
        transaction.transaction_subcategory,
    )
    return sum(value == expected[index] for index, value in enumerate(actual) if value)


def _solution_score(solution: tuple[Transaction, ...], cell: _CellGroup) -> tuple[int, int]:
    return (
        sum(_classification_score(item, cell) for item in solution),
        -len(solution),
    )


def _best_solutions(
    solutions: Iterable[tuple[Transaction, ...]],
    cell: _CellGroup,
) -> list[tuple[Transaction, ...]]:
    unique: dict[tuple[str, ...], tuple[Transaction, ...]] = {}
    for solution in solutions:
        key = tuple(sorted(item.id for item in solution))
        unique[key] = solution
    if not unique:
        return []
    best_score = max(_solution_score(solution, cell) for solution in unique.values())
    return [
        solution
        for solution in unique.values()
        if _solution_score(solution, cell) == best_score
    ][:3]


def _component_solutions(
    cell: _CellGroup,
    candidates: list[Transaction],
) -> tuple[list[tuple[Transaction, ...]], tuple[Transaction, ...]]:
    choices: list[list[Transaction]] = []
    partial: list[Transaction] = []
    for component in cell.components:
        matching = [item for item in candidates if money(abs(item.amount)) == component]
        matching.sort(
            key=lambda item: (
                _classification_score(item, cell),
                item.occurred_on,
                item.id,
            ),
            reverse=True,
        )
        choices.append(matching[:8])
        if matching and matching[0] not in partial:
            partial.append(matching[0])
    if not choices or any(not options for options in choices):
        return [], tuple(partial)
    solutions: list[tuple[Transaction, ...]] = []

    def collect(position: int, selection: tuple[Transaction, ...]) -> None:
        if len(solutions) >= 200:
            return
        if position == len(choices):
            solutions.append(selection)
            return
        selected_ids = {item.id for item in selection}
        for item in choices[position]:
            if item.id not in selected_ids:
                collect(position + 1, (*selection, item))

    collect(0, ())
    return _best_solutions(solutions, cell), tuple(partial)


def _subset_solutions(
    cell: _CellGroup,
    candidates: list[Transaction],
    *,
    max_candidates: int = 45,
    max_items: int = 8,
    max_states: int = 50_000,
) -> list[tuple[Transaction, ...]]:
    target = int(cell.amount * 100)
    usable = [item for item in candidates if 0 < int(money(abs(item.amount)) * 100) <= target]
    usable.sort(
        key=lambda item: (
            _classification_score(item, cell),
            abs(item.amount),
            item.occurred_on,
        ),
        reverse=True,
    )
    usable = usable[:max_candidates]
    states: dict[int, tuple[Transaction, ...]] = {0: ()}
    target_solutions: list[tuple[Transaction, ...]] = []
    for item in usable:
        cents = int(money(abs(item.amount)) * 100)
        additions: dict[int, tuple[Transaction, ...]] = {}
        for subtotal, selection in list(states.items()):
            if len(selection) >= max_items:
                continue
            new_total = subtotal + cents
            if new_total > target:
                continue
            candidate = (*selection, item)
            if new_total == target:
                target_solutions.append(candidate)
                if len(_best_solutions(target_solutions, cell)) >= 3:
                    break
            elif new_total not in states and new_total not in additions:
                additions[new_total] = candidate
        states.update(additions)
        if len(states) > max_states or len(_best_solutions(target_solutions, cell)) >= 3:
            break
    return _best_solutions(target_solutions, cell)


def _transaction_dict(transaction: Transaction) -> dict[str, Any]:
    return {
        "id": transaction.id,
        "date": transaction.occurred_on.isoformat(),
        "description": transaction.description,
        "amount": str(transaction.amount),
        "account_id": transaction.account_id,
        "expense_category": transaction.expense_category,
        "transaction_category": transaction.transaction_category,
        "transaction_subcategory": transaction.transaction_subcategory,
        "classification_origin": transaction.classification_origin,
    }


def _confidence(solution: tuple[Transaction, ...], cell: _CellGroup) -> str:
    scores = [_classification_score(item, cell) for item in solution]
    if scores and all(score == 3 for score in scores):
        return "high"
    if any(scores):
        return "medium"
    return "low"


def reconcile_history(
    history: HistoryParseResult,
    transactions: Iterable[Transaction],
) -> dict[str, Any]:
    """Retorna uma prévia de correspondências sem modificar as transações."""

    all_transactions = list(transactions)
    if any(item.source == "pluggy_api" for item in all_transactions):
        source = "pluggy_api"
    elif any(item.source == "meu_pluggy" for item in all_transactions):
        source = "meu_pluggy"
    else:
        source = "none"
    eligible = [item for item in all_transactions if _eligible(item, source)]
    used_ids: set[str] = set()
    rows: list[dict[str, Any]] = []

    for cell in _group_entries(history.entries):
        candidates = [
            item
            for item in eligible
            if item.id not in used_ids
            and item.occurred_on.strftime("%Y-%m") == cell.period
            and _compatible(item, cell)
        ]
        partial: tuple[Transaction, ...] = ()
        if cell.formula or len(cell.components) > 1:
            solutions, partial = _component_solutions(cell, candidates)
            match_method = "components"
        else:
            solutions = _subset_solutions(cell, candidates)
            match_method = "total"

        status = "unmatched"
        selected: tuple[Transaction, ...] = ()
        alternatives: list[tuple[Transaction, ...]] = []
        if len(solutions) == 1:
            status = "matched"
            selected = solutions[0]
            used_ids.update(item.id for item in selected)
        elif len(solutions) > 1:
            status = "ambiguous"
            alternatives = solutions
        elif partial:
            status = "partial"
            selected = partial

        rows.append(
            {
                "id": f"{cell.period}:{cell.source_cell}",
                "source_cell": cell.source_cell,
                "period": cell.period,
                "category_path": cell.category_path,
                "expense_category": cell.expense_category,
                "transaction_category": cell.transaction_category,
                "transaction_subcategory": cell.transaction_subcategory,
                "sheet_amount": str(cell.amount),
                "components": [str(value) for value in cell.components],
                "formula": cell.formula,
                "status": status,
                "confidence": _confidence(selected, cell) if selected else None,
                "match_method": match_method,
                "candidate_count": len(candidates),
                "already_classified": bool(selected) and all(
                    _classification_score(item, cell) == 3 for item in selected
                ),
                "matched_amount": str(
                    money(sum((abs(item.amount) for item in selected), Decimal(0)))
                ),
                "transactions": [_transaction_dict(item) for item in selected],
                "alternatives": [
                    [_transaction_dict(item) for item in solution]
                    for solution in alternatives
                ],
            }
        )

    status_counts = {
        status: sum(row["status"] == status for row in rows)
        for status in ("matched", "partial", "ambiguous", "unmatched")
    }
    matched_rows = [row for row in rows if row["status"] == "matched"]
    return {
        "source": source,
        "summary": {
            "cells": len(rows),
            **status_counts,
            "matched_transactions": len(used_ids),
            "already_classified": sum(row["already_classified"] for row in matched_rows),
            "sheet_total": str(money(sum((Decimal(row["sheet_amount"]) for row in rows), Decimal(0)))),
            "matched_total": str(money(sum((Decimal(row["sheet_amount"]) for row in matched_rows), Decimal(0)))),
            "parse_issues": len(history.issues),
        },
        "items": rows,
        "issues": [issue.as_dict() for issue in history.issues],
    }
