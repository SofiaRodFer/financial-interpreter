"""PostgreSQL adapter for user tags attached to financial transactions."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from ...modules.finance.ports import TransactionTagRepository
from .session import PostgresDatabase


class PostgresTransactionTagRepository(TransactionTagRepository):
    """Read and replace tags in the authenticated owner's RLS scope."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list_tags(self, transaction_id: str) -> list[str]:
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

    def set_tags(self, transaction_id: str, tags: Iterable[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for value in tags:
            tag = " ".join(str(value).strip().split())[:40]
            key = tag.casefold()
            if not tag or key in seen:
                continue
            seen.add(key)
            cleaned.append(tag)
        if len(cleaned) > 20:
            raise ValueError("Use no máximo 20 tags por transação")

        with self._database.owner_transaction(self._owner_id) as connection:
            exists = connection.execute(
                """
                SELECT 1 FROM finance.transactions
                WHERE owner_id = %s AND id = %s
                """,
                (self._owner_id, transaction_id),
            ).fetchone()
            if exists is None:
                raise KeyError(transaction_id)
            connection.execute(
                """
                DELETE FROM finance.transaction_tags
                WHERE owner_id = %s AND transaction_id = %s
                """,
                (self._owner_id, transaction_id),
            )
            if cleaned:
                connection.cursor().executemany(
                    """
                    INSERT INTO finance.transaction_tags (owner_id, transaction_id, tag)
                    VALUES (%s, %s, %s)
                    """,
                    [(self._owner_id, transaction_id, tag) for tag in cleaned],
                )
        return sorted(cleaned, key=str.casefold)
