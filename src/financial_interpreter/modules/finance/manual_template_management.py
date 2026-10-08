from __future__ import annotations

from datetime import date

from financial_interpreter.modules.finance.manual_templates import ManualTemplate

from .ports import ManualTemplateRepository


class ManualTemplateValidationError(ValueError):
    pass


class ManualTemplateManagementService:
    """Validates and persists reusable templates for manual transaction entry."""

    def __init__(self, repository: ManualTemplateRepository) -> None:
        self.repository = repository

    def list(self) -> list[ManualTemplate]:
        return self.repository.list_manual_templates()

    def create(
        self,
        *,
        name: str,
        occurred_on: date,
        description: str,
        direction: str,
        account_id: str,
        category: str | None,
    ) -> ManualTemplate:
        normalized_name = name.strip()
        normalized_description = description.strip()
        normalized_account_id = account_id.strip() or "manual"
        normalized_direction = direction.strip().lower()
        normalized_category = category.strip() if category and category.strip() else None
        if not normalized_name:
            raise ManualTemplateValidationError("Informe um nome para o template")
        if not normalized_description:
            raise ManualTemplateValidationError("Informe uma descrição")
        if normalized_direction not in {"debit", "credit"}:
            raise ManualTemplateValidationError("Tipo de lançamento inválido")
        template = ManualTemplate.create(
            name=normalized_name,
            occurred_on=occurred_on,
            description=normalized_description,
            direction=normalized_direction,
            account_id=normalized_account_id,
            category=normalized_category,
        )
        self.repository.save_manual_template(template)
        return template

    def delete(self, template_id: str) -> bool:
        return self.repository.delete_manual_template(template_id)
