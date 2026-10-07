"""PostgreSQL reader for an owner's imported Google Sheets history."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from ...modules.finance.ports import HistoricalEntriesRepository
from .session import PostgresDatabase


class PostgresHistoricalEntriesRepository(HistoricalEntriesRepository):
    """Read historical entries only from the authenticated owner's ledger."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list_historical_entries(
        self, source_document_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = """
            SELECT fingerprint, source_document_id, source_sheet_id,
                source_sheet_name, source_cell, period, date_precision,
                expense_category, transaction_category, transaction_subcategory,
                component_index, amount, formula, effective_cell_value, parse_status
            FROM finance.historical_entries
            WHERE owner_id = %s
        """
        parameters: list[Any] = [self._owner_id]
        if source_document_id:
            query += " AND source_document_id = %s"
            parameters.append(source_document_id)
        query += " ORDER BY period, source_cell, component_index"

        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [
            {
                "fingerprint": row[0],
                "source_document_id": row[1],
                "source_sheet_id": row[2],
                "source_sheet_name": row[3],
                "source_cell": row[4],
                "period": row[5],
                "date_precision": row[6],
                "expense_category": row[7],
                "transaction_category": row[8],
                "transaction_subcategory": row[9],
                "component_index": row[10],
                "amount": str(row[11]),
                "formula": row[12],
                "effective_cell_value": row[13],
                "parse_status": row[14],
            }
            for row in rows
        ]
