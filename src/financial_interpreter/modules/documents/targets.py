"""Document target use case shared by the local and hosted repositories."""

from __future__ import annotations

from typing import Any, Protocol

from .target_errors import RuleNotFound, RuleRevisionConflict


class DocumentTargetRepository(Protocol):
    def is_ready(self) -> bool: ...

    def list_targets(self, kind: str) -> list[dict[str, Any]]: ...

    def create_target(
        self,
        kind: str,
        name: str,
        folder_label: str,
        category: str,
        *,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]: ...

    def update_target(
        self,
        target_id: str,
        *,
        kind: str,
        expected_revision: int,
        name: str,
        folder_label: str,
        category: str,
        active: bool,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]: ...


class DocumentTargetService:
    """Validates target choices and delegates persistence to an owner-scoped port."""

    def __init__(self, repository: DocumentTargetRepository) -> None:
        self.repository = repository

    def list_targets(self, kind: str) -> list[dict[str, Any]]:
        if kind not in {"account", "subject"}:
            raise ValueError("Tipo de cadastro inválido")
        return self.repository.list_targets(kind)

    def is_ready(self) -> bool:
        return self.repository.is_ready()

    def create_target(
        self,
        kind: str,
        name: str,
        folder_label: str,
        category: str,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]:
        validate_document_target(kind, name, folder_label, category)
        return self.repository.create_target(
            kind,
            name,
            folder_label,
            category,
            allow_shared_destination=allow_shared_destination,
        )

    def update_target(
        self,
        target_id: str,
        *,
        kind: str,
        expected_revision: int,
        name: str,
        folder_label: str,
        category: str,
        active: bool,
        allow_shared_destination: bool = False,
    ) -> dict[str, Any]:
        validate_document_target(kind, name, folder_label, category)
        if expected_revision < 1:
            raise ValueError("A revisão esperada deve ser positiva")
        return self.repository.update_target(
            target_id,
            kind=kind,
            expected_revision=expected_revision,
            name=name,
            folder_label=folder_label,
            category=category,
            active=active,
            allow_shared_destination=allow_shared_destination,
        )


def validate_document_target(
    kind: str, name: str, folder_label: str, category: str
) -> None:
    if kind not in {"account", "subject"}:
        raise ValueError("Tipo de cadastro inválido")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        raise ValueError("O nome deve ter de 1 a 120 caracteres")
    if not isinstance(folder_label, str) or not 1 <= len(folder_label.strip()) <= 120:
        raise ValueError("Informe um nome lógico de pasta de 1 a 120 caracteres")
    if any(
        char in folder_label for char in ("/", "\\", "\x00")
    ) or folder_label.strip() in {".", ".."}:
        raise ValueError("O nome lógico de pasta deve ser um único componente")
    if kind == "account" and category != "Contas":
        raise ValueError("Conta recorrente usa a categoria Contas")
    if kind == "subject" and category not in {"Notas fiscais", "Outros"}:
        raise ValueError("Assunto avulso usa Notas fiscais ou Outros")


__all__ = [
    "DocumentTargetRepository",
    "DocumentTargetService",
    "RuleNotFound",
    "RuleRevisionConflict",
    "validate_document_target",
]
