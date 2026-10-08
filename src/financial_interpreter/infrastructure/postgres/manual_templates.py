"""PostgreSQL adapter for reusable manual transaction templates."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from financial_interpreter.modules.finance.manual_templates import ManualTemplate

from ...modules.finance.ports import ManualTemplateRepository
from .session import PostgresDatabase


class PostgresManualTemplateRepository(ManualTemplateRepository):
    """Manage enabled templates in the authenticated owner's RLS scope."""

    __slots__ = ("_database", "_owner_id")

    def __init__(self, database: PostgresDatabase, owner_id: UUID | str) -> None:
        self._database = database
        self._owner_id = UUID(str(owner_id))

    def list_manual_templates(self) -> list[ManualTemplate]:
        with self._database.owner_transaction(self._owner_id) as connection:
            rows = connection.execute(
                """
                SELECT id, name, occurred_on, description, direction, account_id,
                       category, enabled
                FROM finance.manual_templates
                WHERE owner_id = %s AND enabled
                ORDER BY created_at, id
                """,
                (self._owner_id,),
            ).fetchall()
        return [self._template_from_row(row) for row in rows]

    def save_manual_template(self, template: ManualTemplate) -> None:
        with self._database.owner_transaction(self._owner_id) as connection:
            connection.execute(
                """
                INSERT INTO finance.manual_templates (
                    owner_id, id, name, occurred_on, description, direction,
                    account_id, category, enabled, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US')
                )
                ON CONFLICT (owner_id, id) DO UPDATE SET
                    name = EXCLUDED.name,
                    occurred_on = EXCLUDED.occurred_on,
                    description = EXCLUDED.description,
                    direction = EXCLUDED.direction,
                    account_id = EXCLUDED.account_id,
                    category = EXCLUDED.category,
                    enabled = EXCLUDED.enabled,
                    updated_at = to_char(
                        now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'
                    )
                """,
                (
                    self._owner_id,
                    template.id,
                    template.name,
                    template.occurred_on,
                    template.description,
                    template.direction,
                    template.account_id,
                    template.category,
                    template.enabled,
                ),
            )

    def delete_manual_template(self, template_id: str) -> bool:
        with self._database.owner_transaction(self._owner_id) as connection:
            result = connection.execute(
                "DELETE FROM finance.manual_templates WHERE owner_id = %s AND id = %s",
                (self._owner_id, template_id),
            )
        return result.rowcount > 0

    @staticmethod
    def _template_from_row(row: tuple[object, ...]) -> ManualTemplate:
        (
            template_id,
            name,
            occurred_on,
            description,
            direction,
            account_id,
            category,
            enabled,
        ) = row
        return ManualTemplate(
            id=str(template_id),
            name=str(name),
            occurred_on=date.fromisoformat(str(occurred_on))
            if isinstance(occurred_on, str)
            else occurred_on,
            description=str(description),
            direction=str(direction),
            account_id=str(account_id),
            category=category,
            enabled=bool(enabled),
        )
