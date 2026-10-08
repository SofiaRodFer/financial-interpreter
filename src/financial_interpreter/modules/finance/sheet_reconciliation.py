from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from ...connectors.sheet_history import HistoryParseResult
from .ports import HistoryWorkbookParser, TransactionQueryRepository
from .reconciliation import reconcile_history


class HistoryWorkbookError(ValueError):
    def __init__(self, filename: str, error: Exception) -> None:
        super().__init__(str(error))
        self.filename = filename


class HistoricalSheetReconciliationService:
    """Compares an uploaded workbook against transactions without writing either."""

    def __init__(
        self,
        repository: TransactionQueryRepository,
        workbook_parser: HistoryWorkbookParser,
    ) -> None:
        self.repository = repository
        self.workbook_parser = workbook_parser

    def reconcile_upload(
        self,
        *,
        content: bytes,
        filename: str,
        worksheet: str,
        year: int,
    ) -> dict[str, Any]:
        document_id = f"reconciliation-upload:{hashlib.sha256(content).hexdigest()}"
        with NamedTemporaryFile(suffix=Path(filename).suffix or ".xlsx") as temporary:
            temporary.write(content)
            temporary.flush()
            try:
                history: HistoryParseResult = self.workbook_parser(
                    temporary.name,
                    sheet_name=worksheet,
                    year=year,
                    source_document_id=document_id,
                )
            except Exception as exc:
                raise HistoryWorkbookError(filename, exc) from exc
        return reconcile_history(history, self.repository.list())
