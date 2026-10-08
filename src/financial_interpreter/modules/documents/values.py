"""Shared normalization and payment-group semantics for documents."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any


def normalize_document_amount(raw: str) -> str:
    value = raw.strip().replace("R$", "").replace(" ", "")
    if not value:
        return ""
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    integer_part = value.split(".", 1)[0].lstrip("0")
    if len(integer_part) > 18 or not re.fullmatch(r"\d+(?:\.\d{1,2})?", value):
        raise ValueError("Informe um valor monetário com até duas casas decimais")
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("Informe um valor monetário válido") from error
    if not amount.is_finite() or amount < 0 or amount.as_tuple().exponent < -2:
        raise ValueError("O valor precisa ser positivo ou zero")
    return f"{amount.quantize(Decimal('0.01')):.2f}"


def bill_payment_role(values: dict[str, Any]) -> str | None:
    document_type = values.get("document_type")
    if document_type in {"bill", "bank_slip"}:
        return "bill"
    if document_type == "payment_receipt":
        return "payment_receipt"
    return None


__all__ = ["bill_payment_role", "normalize_document_amount"]
