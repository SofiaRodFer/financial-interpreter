from __future__ import annotations

import hashlib
from dataclasses import dataclass

from financial_interpreter.connectors.csv_import import parse_csv_bytes
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.normalization import normalize_transaction

from .account_persistence import persist_transaction_accounts
from .ports import CSVTransactionImportRepository
from .rule_application import TransactionRuleApplicationService


@dataclass(frozen=True)
class CSVImportFile:
    name: str
    content: bytes


@dataclass(frozen=True)
class CSVImportSummary:
    count: int
    files: list[str]
    issues: list[dict]


class CSVImportDocumentError(ValueError):
    def __init__(self, filename: str, error: Exception) -> None:
        super().__init__(str(error))
        self.filename = filename


class TransactionCSVImportService:
    """Parses, classifies, and stores imported CSV transaction batches."""

    def __init__(
        self,
        repository: CSVTransactionImportRepository,
        rule_application: TransactionRuleApplicationService,
    ) -> None:
        self.repository = repository
        self.rule_application = rule_application

    def import_files(self, files: list[CSVImportFile]) -> CSVImportSummary:
        normalized: list[Transaction] = []
        imported_files: list[str] = []
        issues: list[dict] = []
        for item in files:
            document_id = f"csv-upload:{hashlib.sha256(item.content).hexdigest()}"
            try:
                result = parse_csv_bytes(
                    item.content,
                    source_name=item.name,
                    document_id=document_id,
                )
            except Exception as exc:
                raise CSVImportDocumentError(item.name, exc) from exc
            normalized.extend(
                normalize_transaction(
                    record,
                    source="csv",
                    account_id=str(record.get("account_id") or "csv"),
                )
                for record in result.records
            )
            issues.extend({"file": item.name, **issue} for issue in result.issues)
            imported_files.append(item.name)

        normalized = self.rule_application.apply(normalized)
        persist_transaction_accounts(self.repository, normalized)
        self.repository.upsert_many(normalized)
        return CSVImportSummary(len(normalized), imported_files, issues)
