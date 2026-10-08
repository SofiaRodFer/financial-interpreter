from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping
from uuid import uuid4
from zoneinfo import ZoneInfo

from financial_interpreter.modules.finance.domain import (
    Transaction,
    money,
    normalize_description,
)

AUTO_TRANSFER_CATEGORY = "Autotransferência"
AUTO_TRANSFER_PATH = ("Autotransferências", "Autotransferências", AUTO_TRANSFER_CATEGORY)
LOCAL_TIMEZONE = ZoneInfo("America/Sao_Paulo")
_SELF_NAME = "SOFIA RODRIGUES FERREIRA"
_BILL_PAYMENT_RE = re.compile(
    r"(?:\bPAGAMENTO\b|\bPAGTO\b|\bPGTO\b|\bPAG\b).*\bFATURA\b"
    r"|\bFATURA\b.*(?:\bPAGAMENTO\b|\bPAGTO\b|\bPGTO\b|\bPAG\b)"
)
_CREDIT_CARD_PAYMENT_CATEGORY = "CREDIT CARD PAYMENT"
_SAME_PERSON_TRANSFER_CATEGORY = "SAME PERSON TRANSFER"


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
    nested_raw = raw.get("raw") if isinstance(raw.get("raw"), Mapping) else {}
    nested_transaction = (
        nested_raw.get("transaction")
        if isinstance(nested_raw, Mapping) and isinstance(nested_raw.get("transaction"), Mapping)
        else {}
    )

    def field(name: str, *aliases: str) -> Any:
        for candidate in (name, *aliases):
            if raw.get(candidate) is not None:
                return raw.get(candidate)
            if nested_transaction.get(candidate) is not None:
                return nested_transaction.get(candidate)
        return None

    amount = parse_money(raw.get("amount", 0))
    direction = str(raw.get("direction", "")).lower()
    if direction in {"debit", "débito", "debit_outflow", "expense"}:
        amount = -abs(amount)
    elif direction in {"credit", "crédito", "credit_inflow", "income"}:
        amount = abs(amount)

    original_amount = amount
    original_currency = str(raw.get("currency") or "BRL")
    account_amount = field("amount_in_account_currency", "amountInAccountCurrency")
    account_currency = field("account_currency", "accountCurrencyCode")
    if account_amount is not None and account_currency and str(account_currency).upper() != original_currency.upper():
        amount = parse_money(account_amount)
        if direction in {"debit", "débito", "debit_outflow", "expense"}:
            amount = -abs(amount)
        elif direction in {"credit", "crédito", "credit_inflow", "income"}:
            amount = abs(amount)
        currency = str(account_currency)
    else:
        original_amount = None
        original_currency = None
        currency = str(raw.get("currency") or "BRL")

    description = str(raw.get("description") or raw.get("description_raw") or "")
    source_category = field("category") or None
    category = None
    expense_category = None
    transaction_category = None
    transaction_subcategory = None
    classification_origin = None
    excluded = (
        is_automatic_transfer(description)
        or is_credit_card_bill_payment(source_category)
        or is_same_person_transfer(source_category)
    )
    if excluded:
        category = AUTO_TRANSFER_CATEGORY
        expense_category, transaction_category, transaction_subcategory = AUTO_TRANSFER_PATH
        classification_origin = "system"

    return Transaction(
        id=str(raw.get("id") or uuid4()),
        source=source,
        account_id=str(raw.get("account_id") or account_id),
        occurred_on=parse_date(raw.get("date") or raw.get("occurred_on")),
        description=description,
        amount=amount,
        currency=currency,
        original_amount=original_amount,
        original_currency=original_currency,
        external_id=str(raw["external_id"]) if raw.get("external_id") else None,
        source_category=str(source_category) if source_category else None,
        category=category,
        expense_category=expense_category,
        transaction_category=transaction_category,
        transaction_subcategory=transaction_subcategory,
        classification_origin=classification_origin,
        kind=str(raw.get("kind") or "unknown"),
        status="excluded" if excluded else str(field("status") or "pending").lower(),
        excluded=excluded,
        raw=dict(raw),
        occurred_at=str(field("occurred_at", "date") or "") or None,
        source_created_at=str(field("source_created_at", "createdAt") or "") or None,
        source_updated_at=str(field("source_updated_at", "updatedAt") or "") or None,
        source_category_id=str(field("source_category_id", "categoryId") or "") or None,
        provider_code=str(field("provider_code", "providerCode") or "") or None,
        provider_id=str(field("provider_id", "providerId") or "") or None,
        operation_type=str(field("operation_type", "operationType") or "") or None,
        operation_type_additional_info=str(field("operation_type_additional_info", "operationTypeAdditionalInfo") or "") or None,
        payment_method=str(field("payment_method") or "") or None,
        payer_name=str(field("payer_name") or "") or None,
        receiver_name=str(field("receiver_name") or "") or None,
        merchant_name=str(field("merchant_name") or "") or None,
        merchant_business_name=str(field("merchant_business_name") or "") or None,
        merchant_cnpj=str(field("merchant_cnpj") or "") or None,
        merchant_category=str(field("merchant_category") or "") or None,
        installment_number=field("installment_number", "installmentNumber"),
        total_installments=field("total_installments", "totalInstallments"),
        total_amount=field("total_amount", "totalAmount"),
        purchase_date=str(field("purchase_date", "purchaseDate") or "") or None,
    )


def is_automatic_transfer(description: str) -> bool:
    normalized = normalize_description(description)
    return _SELF_NAME in normalized or bool(_BILL_PAYMENT_RE.search(normalized))


def is_credit_card_bill_payment(source_category: str | None) -> bool:
    """Identifica a baixa de fatura sinalizada pela própria instituição."""
    return normalize_description(source_category or "") == _CREDIT_CARD_PAYMENT_CATEGORY


def is_same_person_transfer(source_category: str | None) -> bool:
    """Usa o sinal explícito da Pluggy para transferências entre contas próprias."""
    return normalize_description(source_category or "") == _SAME_PERSON_TRANSFER_CATEGORY


def classify(transaction: Transaction, rules: Mapping[str, str]) -> Transaction:
    text = transaction.normalized_description
    for keyword, category in rules.items():
        if keyword.upper() in text:
            return Transaction(**{**transaction.__dict__, "category": category})
    return transaction
