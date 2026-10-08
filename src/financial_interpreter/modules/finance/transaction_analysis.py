from __future__ import annotations

from datetime import date
from typing import Any

from financial_interpreter.modules.finance.analysis import analyze_periods

from .ports import TransactionAnalysisRepository


class TransactionAnalysisService:
    """Builds current and comparison views from the stored financial history."""

    def __init__(self, repository: TransactionAnalysisRepository) -> None:
        self.repository = repository

    def analyze(
        self,
        *,
        start: date | None = None,
        end: date | None = None,
        compare_start: date | None = None,
        compare_end: date | None = None,
    ) -> dict[str, Any]:
        transactions = self.repository.list()
        if not transactions:
            default_day = date.today()
            start = start or default_day
            end = end or start
        else:
            start = start or min(item.occurred_on for item in transactions)
            end = end or max(item.occurred_on for item in transactions)

        return analyze_periods(
            transactions,
            start=start,
            end=end,
            compare_start=compare_start,
            compare_end=compare_end,
            investment_snapshots=self.repository.list_investment_snapshots(),
        )
