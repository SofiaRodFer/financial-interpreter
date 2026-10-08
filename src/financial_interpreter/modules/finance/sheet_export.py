from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime

from financial_interpreter.modules.finance.domain import Transaction

from .ports import GoogleSheetsTransactionGateway, TransactionSheetExportRepository


class TransactionSheetExportService:
    """Plans spreadsheet changes and records local sync state after successful writes."""

    def __init__(
        self,
        repository: TransactionSheetExportRepository,
        sheets: GoogleSheetsTransactionGateway,
    ) -> None:
        self.repository = repository
        self.sheets = sheets

    def preview(self, transaction_ids: Iterable[str] | None = None) -> dict:
        prepared = self._prepare(transaction_ids)
        return self.sheets.preview_transactions(prepared)

    def export(self, transaction_ids: Iterable[str] | None = None) -> dict:
        prepared = self._prepare(transaction_ids)
        summary = self.sheets.sync_transactions(prepared)
        changes = summary.get("changes", {})
        synced_ids = set(
            changes.get("inserted", [])
            + changes.get("updated", [])
            + changes.get("unchanged", [])
        )
        for item in prepared:
            if item.id in synced_ids:
                self.repository.upsert(item)
        return summary

    def _prepare(self, transaction_ids: Iterable[str] | None) -> list[Transaction]:
        items = self.repository.list(include_replaced=True)
        requested_ids = set(transaction_ids or [])
        if requested_ids:
            by_id = {item.id: item for item in items}
            related_ids: set[str] = set()
            for transaction_id in requested_ids:
                item = by_id.get(transaction_id)
                if item is None:
                    continue
                if item.parent_id:
                    related_ids.add(item.parent_id)
                child_ids = item.raw.get("children", [])
                if isinstance(child_ids, list):
                    related_ids.update(str(child_id) for child_id in child_ids)
                related_ids.update(
                    child.id for child in items if child.parent_id == item.id
                )
            selected_ids = requested_ids | related_ids
            items = [item for item in items if item.id in selected_ids]

        account_aliases = {
            item["account_id"]: item["alias"]
            for item in self.repository.list_accounts()
            if item.get("alias")
        }
        export_timestamp = datetime.now(UTC).isoformat()
        prepared: list[Transaction] = []
        for item in items:
            raw = dict(item.raw)
            account_alias = account_aliases.get(item.account_id)
            if account_alias:
                raw["_account_alias"] = account_alias
            else:
                raw.pop("_account_alias", None)
            prepared_item = replace(item, raw=raw)
            export_hash = self.sheets.export_hash(prepared_item)
            prepared.append(
                replace(
                    prepared_item,
                    exported_at=(
                        item.exported_at
                        if item.export_hash == export_hash
                        else export_timestamp
                    ),
                    export_hash=export_hash,
                )
            )
        return prepared
