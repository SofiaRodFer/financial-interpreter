from __future__ import annotations

from typing import Any

from .ports import HistoricalEntriesRepository


class HistoricalEntriesService:
    """Lists imported Google Sheets history through the domain repository port."""

    def __init__(self, repository: HistoricalEntriesRepository) -> None:
        self.repository = repository

    def list(self, source_document_id: str | None = None) -> list[dict[str, Any]]:
        return self.repository.list_historical_entries(source_document_id)
