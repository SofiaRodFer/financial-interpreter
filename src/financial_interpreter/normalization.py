from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping
from uuid import uuid4
from zoneinfo import ZoneInfo

from .domain import Transaction, money, normalize_description


AUTO_TRANSFER_CATEGORY = "Autotransferência"
LOCAL_TIMEZONE = ZoneInfo("America/Sao_Paulo")
_SELF_NAME = "SOFIA RODRIGUES FERREIRA"
_BILL_PAYMENT_RE = re.compile(
    r"(?:\bPAGAMENTO\b|\bPAGTO\b|\bPGTO\b|\bPAG\b).*\bFATURA\b"
    r"|\bFATURA\b.*(?:\bPAGAMENTO\b|\bPAGTO\b|\bPGTO\b|\bPAG\b)"
)


def parse_money(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return money(value)
    if isinstance(value, (int, float)):
        return money(value)
    text = str(value).strip().replace("R$", "").replace(" ", "")
    negative = text.startswith("-") or (text.startswith("(") and text.endswith(")"))
    text = text.strip("()-")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", text):
        # Some localized views render a whole amount as ``R$ 8,949``.
        # A separator followed by groups of three is a thousands separator.
        text = text.replace(".", "").replace(",", "")
    elif "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    amount = money(text or "0")
    return -amount if negative else amount


def parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(LOCAL_TIMEZONE)
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(LOCAL_TIMEZONE)
        return parsed.date()
    except ValueError:
        pass
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    raise ValueError(f"Data não reconhecida: {value!r}")


def normalize_transaction(
    raw: Mapping[str, Any],
    *,
    source: str,
    account_id: str,
) -> Transaction:
    amount = parse_money(raw.get("amount", 0))
    direction = str(raw.get("direction", "")).lower()
    if direction in {"debit", "débito", "debit_outflow", "expense"}:
        amount = -abs(amount)
    elif direction in {"credit", "crédito", "credit_inflow", "income"}:
        amount = abs(amount)

    description = str(raw.get("description") or raw.get("description_raw") or "")
    source_category = raw.get("category") or None
    category = None
    expense_category = None
    transaction_category = None
    transaction_subcategory = None
    classification_origin = None
    if is_automatic_transfer(description):
        category = AUTO_TRANSFER_CATEGORY
        classification_origin = "system"

    return Transaction(
        id=str(raw.get("id") or uuid4()),
        source=source,
        account_id=str(raw.get("account_id") or account_id),
        occurred_on=parse_date(raw.get("date") or raw.get("occurred_on")),
        description=description,
        amount=amount,
        currency=str(raw.get("currency") or "BRL"),
        external_id=str(raw["external_id"]) if raw.get("external_id") else None,
        source_category=str(source_category) if source_category else None,
        category=category,
        expense_category=expense_category,
        transaction_category=transaction_category,
        transaction_subcategory=transaction_subcategory,
        classification_origin=classification_origin,
        kind=str(raw.get("kind") or "unknown"),
        raw=dict(raw),
    )


def is_automatic_transfer(description: str) -> bool:
    normalized = normalize_description(description)
    return _SELF_NAME in normalized or bool(_BILL_PAYMENT_RE.search(normalized))


def classify(transaction: Transaction, rules: Mapping[str, str]) -> Transaction:
    text = transaction.normalized_description
    for keyword, category in rules.items():
        if keyword.upper() in text:
            return Transaction(**{**transaction.__dict__, "category": category})
    return transaction
