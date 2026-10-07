"""PostgreSQL adapter for owner-scoped, non-secret application settings."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from ...modules.settings_management import SettingsManagementRepository
from .session import PostgresDatabase


class PostgresSettingsManagementRepository(SettingsManagementRepository):
    """Persist settings under the authenticated owner's RLS context."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list_settings(self) -> dict[str, dict[str, Any]]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """
                SELECT key, value, is_secret, updated_at
                FROM finance.app_settings
                WHERE owner_id = %s
                ORDER BY key
                """,
                (self._owner_id,),
            ).fetchall()

        return {
            str(key): {
                "value": value,
                "is_secret": bool(is_secret),
                "updated_at": updated_at,
            }
            for key, value, is_secret, updated_at in rows
        }

    def set_setting(
        self,
        key: str,
        value: str | None,
        *,
        is_secret: bool = False,
    ) -> None:
        normalized_key = key.strip()
        if not normalized_key:
            raise ValueError("Informe a chave da configuração")
        if is_secret and value is not None:
            raise ValueError("Valores secretos não podem ser persistidos no PostgreSQL")

        with self._database.owner_transaction(self._owner_id) as connection:
            if value is None and not is_secret:
                connection.execute(
                    "DELETE FROM finance.app_settings WHERE owner_id = %s AND key = %s",
                    (self._owner_id, normalized_key),
                )
                return

            connection.execute(
                """
                INSERT INTO finance.app_settings (owner_id, key, value, is_secret)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (owner_id, key) DO UPDATE SET
                    value = EXCLUDED.value,
                    is_secret = EXCLUDED.is_secret,
                    updated_at = to_char(
                        now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'
                    )
                """,
                (self._owner_id, normalized_key, value, is_secret),
            )
