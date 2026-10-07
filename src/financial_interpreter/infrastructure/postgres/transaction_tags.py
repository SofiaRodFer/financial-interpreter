"""PostgreSQL adapter for user tags attached to financial transactions."""

from __future__ import annotations

from uuid import UUID

from .session import PostgresDatabase


class PostgresTransactionTagReader:
    """Read tags in an owner scope resolved from server-side authentication."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list(self, transaction_id: str) -> list[str]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """
                SELECT tag FROM finance.transaction_tags
                WHERE owner_id = %s AND transaction_id = %s
                ORDER BY lower(tag), tag
                """,
                (self._owner_id, transaction_id),
            ).fetchall()
        return [str(row[0]) for row in rows]
