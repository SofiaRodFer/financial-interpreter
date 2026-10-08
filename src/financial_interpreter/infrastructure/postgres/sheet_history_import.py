"""PostgreSQL persistence for imported Google Sheets history."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from uuid import UUID

from financial_interpreter.connectors.sheet_history import HistoricalEntry

from ...modules.finance.ports import HistoricalSheetImportRepository
from .session import PostgresDatabase


class PostgresHistoricalSheetImportRepository(HistoricalSheetImportRepository):
    """Synchronize parsed history snapshots inside one owner's finance ledger."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def sync_historical_entries(
        self, entries: Iterable[HistoricalEntry]
    ) -> dict[str, int]:
        items = list(entries)
        if not items:
            return {"inserted": 0, "updated": 0, "removed": 0}

        grouped: dict[str, list[HistoricalEntry]] = defaultdict(list)
        for entry in items:
            grouped[entry.source_document_id].append(entry)

        counts = {"inserted": 0, "updated": 0, "removed": 0}
        with self._database.owner_transaction(self._owner_id) as connection:
            for document_id, document_entries in grouped.items():
                rows = connection.execute(
                    "SELECT fingerprint FROM finance.historical_entries "
                    "WHERE owner_id = %s AND source_document_id = %s",
                    (self._owner_id, document_id),
                ).fetchall()
                existing = {str(row[0]) for row in rows}
                fingerprints = {entry.fingerprint for entry in document_entries}
                obsolete = existing - fingerprints
                if obsolete:
                    cursor = connection.execute(
                        "DELETE FROM finance.historical_entries "
                        "WHERE owner_id = %s AND source_document_id = %s "
                        "AND fingerprint = ANY(%s)",
                        (self._owner_id, document_id, list(obsolete)),
                    )
                    counts["removed"] += cursor.rowcount

                for entry in document_entries:
                    counts[
                        "updated" if entry.fingerprint in existing else "inserted"
                    ] += 1
                    connection.execute(
                        """
                        INSERT INTO finance.historical_entries (
                            owner_id, fingerprint, source_document_id,
                            source_sheet_id, source_sheet_name, source_cell, period,
                            date_precision, expense_category, transaction_category,
                            transaction_subcategory, component_index, amount, formula,
                            effective_cell_value, parse_status
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s
                        )
                        ON CONFLICT (owner_id, fingerprint) DO UPDATE SET
                            source_document_id = EXCLUDED.source_document_id,
                            source_sheet_id = EXCLUDED.source_sheet_id,
                            source_sheet_name = EXCLUDED.source_sheet_name,
                            source_cell = EXCLUDED.source_cell,
                            period = EXCLUDED.period,
                            date_precision = EXCLUDED.date_precision,
                            expense_category = EXCLUDED.expense_category,
                            transaction_category = EXCLUDED.transaction_category,
                            transaction_subcategory = EXCLUDED.transaction_subcategory,
                            component_index = EXCLUDED.component_index,
                            amount = EXCLUDED.amount,
                            formula = EXCLUDED.formula,
                            effective_cell_value = EXCLUDED.effective_cell_value,
                            parse_status = EXCLUDED.parse_status,
                            updated_at = to_char(
                                now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'
                            )
                        """,
                        (
                            self._owner_id,
                            entry.fingerprint,
                            entry.source_document_id,
                            entry.source_sheet_id,
                            entry.source_sheet_name,
                            entry.source_cell,
                            entry.period,
                            entry.date_precision,
                            entry.expense_category,
                            entry.transaction_category,
                            entry.transaction_subcategory,
                            entry.component_index,
                            entry.amount,
                            entry.formula,
                            str(entry.effective_cell_value),
                            entry.parse_status,
                        ),
                    )
        return counts
