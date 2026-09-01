from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from uuid import uuid4


@dataclass(frozen=True)
class ManualTemplate:
    """Campos reutilizáveis para um lançamento manual, sem valor fixo."""

    id: str
    name: str
    occurred_on: date
    description: str
    direction: str
    account_id: str
    category: str | None = None
    enabled: bool = True

    @classmethod
    def create(
        cls,
        *,
        name: str,
        occurred_on: date,
        description: str,
        direction: str,
        account_id: str,
        category: str | None = None,
    ) -> "ManualTemplate":
        return cls(
            id=str(uuid4()),
            name=name.strip(),
            occurred_on=occurred_on,
            description=description.strip(),
            direction=direction.strip().lower(),
            account_id=account_id.strip() or "manual",
            category=category.strip() if category else None,
        )
