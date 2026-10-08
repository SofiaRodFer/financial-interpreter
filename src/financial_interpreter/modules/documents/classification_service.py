"""Shared use case for manually reviewing document classifications."""

from __future__ import annotations

import re
from typing import Any, Protocol

DOCUMENT_CATEGORIES = ("Contas", "Notas fiscais", "Outros")
DOCUMENT_TYPES = (
    "unknown",
    "bill",
    "payment_receipt",
    "bank_slip",
    "nfe",
    "nfce",
    "nfse",
    "receipt",
    "other",
)
_PERIOD = re.compile(r"^20\d{2}-(0[1-9]|1[0-2])$")


class DocumentClassificationRepository(Protocol):
    def is_ready(self) -> bool: ...

    def target_matches_category(self, target_id: str, category: str) -> bool: ...

    def update_classification(
        self,
        document_id: str,
        expected_revision: int,
        payload: dict[str, str],
        rule_suggestion: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class DocumentClassificationService:
    """Validate the review once, then let the adapter persist an atomic revision."""

    def __init__(self, repository: DocumentClassificationRepository) -> None:
        self.repository = repository

    def is_ready(self) -> bool:
        return self.repository.is_ready()

    def revise_classification(
        self,
        document_id: str,
        *,
        expected_revision: int,
        document_type: str,
        category: str,
        target_name: str,
        period: str,
        amount: str,
        target_id: str = "",
        rule_suggestion: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if document_type not in DOCUMENT_TYPES:
            raise ValueError("Tipo documental inválido")
        if category not in DOCUMENT_CATEGORIES:
            raise ValueError("Categoria documental inválida")
        if target_id and not self.repository.target_matches_category(
            target_id, category
        ):
            raise ValueError("Selecione um cadastro ativo compatível com a categoria")
        if len(target_name.strip()) > 120:
            raise ValueError("O nome da conta ou assunto deve ter até 120 caracteres")
        if period and not _PERIOD.fullmatch(period):
            raise ValueError("Informe um período válido no formato AAAA-MM")
        if category == "Contas" and period:
            year, month = (int(part) for part in period.split("-"))
            if year < 1900 or month not in range(1, 13):
                raise ValueError("Competência inválida")
        if len(amount) > 32:
            raise ValueError("O valor informado é longo demais")

        item = self.repository.update_classification(
            document_id,
            expected_revision,
            {
                "document_type": document_type,
                "category": category,
                "target_name": target_name,
                "target_id": target_id,
                "period": period,
                "amount": amount,
            },
            rule_suggestion=rule_suggestion,
        )
        item.pop("storage_key", None)
        return item


__all__ = [
    "DOCUMENT_CATEGORIES",
    "DOCUMENT_TYPES",
    "DocumentClassificationRepository",
    "DocumentClassificationService",
]
