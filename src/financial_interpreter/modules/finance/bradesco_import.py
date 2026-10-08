from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Protocol

from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.normalization import normalize_transaction

from .account_persistence import persist_transaction_accounts
from .ports import BradescoTransactionImportRepository
from .rule_application import TransactionRuleApplicationService


class BradescoPDFReader(Protocol):
    def parse(
        self,
        path: str | Path,
        *,
        source_name: str | None = None,
        document_id: str | None = None,
        password: str | None = None,
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class BradescoImportFile:
    name: str
    path: Path | None = None
    content: bytes | None = None
    document_id: str | None = None

    def __post_init__(self) -> None:
        if (self.path is None) == (self.content is None):
            raise ValueError("Informe o caminho local ou os bytes do PDF")
        if self.content is not None and not self.document_id:
            raise ValueError("Upload Bradesco precisa de uma identidade estável")


class BradescoImportDocumentError(ValueError):
    def __init__(self, filename: str, error: Exception) -> None:
        super().__init__(str(error))
        self.filename = filename


@dataclass(frozen=True)
class BradescoImportSummary:
    count: int
    files: list[str]
    persistence: dict[str, Any]


class BradescoImportService:
    """Reads statement PDFs, applies current rules, and reconciles rows in SQLite."""

    def __init__(
        self,
        repository: BradescoTransactionImportRepository,
        rule_application: TransactionRuleApplicationService,
        parser: BradescoPDFReader,
    ) -> None:
        self.repository = repository
        self.rule_application = rule_application
        self.parser = parser

    def import_files(
        self,
        files: list[BradescoImportFile],
        *,
        password: str | None = None,
    ) -> BradescoImportSummary:
        normalized: list[Transaction] = []
        imported_files: list[str] = []
        for item in files:
            try:
                raw_records = self._parse(item, password=password or None)
            except Exception as exc:
                raise BradescoImportDocumentError(item.name, exc) from exc
            for record in raw_records:
                if item.content is not None:
                    record.setdefault("raw", {})["uploaded_filename"] = item.name
                normalized.append(
                    normalize_transaction(
                        record,
                        source="bradesco_pdf",
                        account_id="bradesco-card",
                    )
                )
            imported_files.append(item.name)

        normalized = self.rule_application.apply(normalized)
        persist_transaction_accounts(self.repository, normalized)
        persistence = self.repository.import_bradesco_transactions(normalized)
        return BradescoImportSummary(len(normalized), imported_files, persistence)

    def _parse(
        self,
        item: BradescoImportFile,
        *,
        password: str | None,
    ) -> list[dict[str, Any]]:
        if item.path is not None:
            return self.parser.parse(item.path, password=password)

        with NamedTemporaryFile(suffix=".pdf") as temporary:
            temporary.write(item.content or b"")
            temporary.flush()
            return self.parser.parse(
                temporary.name,
                source_name=item.name,
                document_id=item.document_id,
                password=password,
            )
