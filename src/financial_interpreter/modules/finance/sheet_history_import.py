from __future__ import annotations

from dataclasses import dataclass

from financial_interpreter.connectors.sheet_history import HistoryParseResult

from .ports import GoogleSheetsHistoryReader, HistoricalSheetImportRepository


@dataclass(frozen=True)
class GoogleSheetHistoryImportResult:
    parsed: HistoryParseResult
    persistence: dict[str, int]


class GoogleSheetHistoryImportService:
    """Reads a Google worksheet and synchronizes its parsed entries locally."""

    def __init__(
        self,
        repository: HistoricalSheetImportRepository,
        sheets: GoogleSheetsHistoryReader,
    ) -> None:
        self.repository = repository
        self.sheets = sheets

    def import_history(self, *, worksheet: str, year: int) -> GoogleSheetHistoryImportResult:
        parsed = self.sheets.read_history(worksheet=worksheet, year=year)
        persistence = self.repository.sync_historical_entries(parsed.entries)
        return GoogleSheetHistoryImportResult(parsed, persistence)
