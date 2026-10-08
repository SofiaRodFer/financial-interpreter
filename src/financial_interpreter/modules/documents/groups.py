"""Shared use case and invariants for confirmed bill-payment groups."""

from __future__ import annotations

from typing import Any, Protocol

from .errors import InvalidDocumentGroup


class DocumentGroupRepository(Protocol):
    def is_grouping_ready(self) -> bool: ...

    def create_bill_payment_group(
        self,
        primary_document_id: str,
        related_document_id: str,
        *,
        expected_primary_revision: int,
        expected_related_revision: int,
    ) -> dict[str, Any]: ...

    def add_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_anchor_revision: int,
        expected_related_revision: int,
        expected_group_revision: int,
    ) -> dict[str, Any]: ...

    def remove_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_group_revision: int,
    ) -> dict[str, Any]: ...


class DocumentGroupService:
    """Keep local and hosted group routes on one operation contract."""

    def __init__(self, repository: DocumentGroupRepository) -> None:
        self.repository = repository

    def is_grouping_ready(self) -> bool:
        return self.repository.is_grouping_ready()

    def create_bill_payment_group(
        self,
        primary_document_id: str,
        related_document_id: str,
        *,
        expected_primary_revision: int,
        expected_related_revision: int,
    ) -> dict[str, Any]:
        return self.repository.create_bill_payment_group(
            primary_document_id,
            related_document_id,
            expected_primary_revision=expected_primary_revision,
            expected_related_revision=expected_related_revision,
        )

    def add_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_anchor_revision: int,
        expected_related_revision: int,
        expected_group_revision: int,
    ) -> dict[str, Any]:
        return self.repository.add_bill_payment_member(
            anchor_document_id,
            group_id,
            related_document_id,
            expected_anchor_revision=expected_anchor_revision,
            expected_related_revision=expected_related_revision,
            expected_group_revision=expected_group_revision,
        )

    def remove_bill_payment_member(
        self,
        anchor_document_id: str,
        group_id: str,
        related_document_id: str,
        *,
        expected_group_revision: int,
    ) -> dict[str, Any]:
        return self.repository.remove_bill_payment_member(
            anchor_document_id,
            group_id,
            related_document_id,
            expected_group_revision=expected_group_revision,
        )


def validate_group_classifications(
    primary: dict[str, Any], related: dict[str, Any]
) -> None:
    if primary["role"] == related["role"]:
        raise InvalidDocumentGroup(
            "O grupo precisa de uma fatura ou boleto e um comprovante"
        )
    validate_group_metadata({}, primary)
    validate_group_metadata({}, related)
    bill = primary if primary["role"] == "bill" else related
    receipt = related if bill is primary else primary
    bill_target = bill["values"].get("target_id") or ""
    receipt_target = receipt["values"].get("target_id") or ""
    bill_period = bill["values"].get("competence") or ""
    receipt_period = receipt["values"].get("competence") or ""
    if bill_target and receipt_target and bill_target != receipt_target:
        raise InvalidDocumentGroup("A conta recorrente dos documentos é diferente")
    if bill_period and receipt_period and bill_period != receipt_period:
        raise InvalidDocumentGroup("A competência dos documentos é diferente")


def validate_group_metadata(group: dict[str, Any], document: dict[str, Any]) -> None:
    values = document["values"]
    if not values.get("confirmed") or values.get("category") != "Contas":
        raise InvalidDocumentGroup(
            "Confirme os dois documentos na categoria Contas antes de vinculá-los"
        )
    target_id = values.get("target_id") or None
    competence = values.get("competence") or None
    group_account = group.get("account_id")
    group_competence = group.get("competence")
    if group_account and target_id and group_account != target_id:
        raise InvalidDocumentGroup("A conta recorrente é diferente da desta cobrança")
    if group_competence and competence and group_competence != competence:
        raise InvalidDocumentGroup("A competência é diferente da desta cobrança")


__all__ = [
    "DocumentGroupRepository",
    "DocumentGroupService",
    "validate_group_classifications",
    "validate_group_metadata",
]
