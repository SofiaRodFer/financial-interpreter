from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.transaction_analysis import (
    TransactionAnalysisService,
)


class InMemoryAnalysisRepository:
    def __init__(self, items=None, snapshots=None):
        self.items = list(items or [])
        self.snapshots = list(snapshots or [])
        self.transaction_reads = 0
        self.snapshot_reads = 0

    def list(self):
        self.transaction_reads += 1
        return self.items

    def list_investment_snapshots(self):
        self.snapshot_reads += 1
        return self.snapshots


def transaction(identifier: str, occurred_on: date) -> Transaction:
    return Transaction(
        id=identifier,
        source="fixture",
        account_id="account",
        occurred_on=occurred_on,
        description=identifier,
        amount=Decimal("-10"),
    )


def test_analysis_derives_missing_bounds_and_includes_investment_snapshots():
    repository = InMemoryAnalysisRepository(
        [
            transaction("first", date(2026, 8, 2)),
            transaction("last", date(2026, 9, 7)),
        ],
        [{"investment_id": "cdb", "captured_on": "2026-09-07", "balance": "100"}],
    )
    service = TransactionAnalysisService(repository)

    result = service.analyze(end=date(2026, 9, 7))

    assert result["current"]["period"]["start"] == "2026-08-02"
    assert result["current"]["period"]["end"] == "2026-09-07"
    assert result["current"]["investments"]["portfolio"]["balance"] == "100.00"
    assert repository.transaction_reads == 1
    assert repository.snapshot_reads == 1


def test_empty_analysis_uses_today_and_keeps_explicit_single_day_range():
    repository = InMemoryAnalysisRepository()
    service = TransactionAnalysisService(repository)

    default_result = service.analyze()
    explicit_result = service.analyze(start=date(2026, 9, 5))

    assert default_result["current"]["period"]["start"] == date.today().isoformat()
    assert default_result["current"]["period"]["end"] == date.today().isoformat()
    assert explicit_result["current"]["period"]["start"] == "2026-09-05"
    assert explicit_result["current"]["period"]["end"] == "2026-09-05"


def test_analysis_preserves_period_validation_errors():
    service = TransactionAnalysisService(InMemoryAnalysisRepository())

    with pytest.raises(ValueError, match="início do período"):
        service.analyze(start=date(2026, 9, 2), end=date(2026, 9, 1))

    with pytest.raises(ValueError, match="início e fim do período de comparação"):
        service.analyze(compare_start=date(2026, 8, 1))
