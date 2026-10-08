from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

CENT = Decimal("0.01")


def money(value: Decimal | int | float | str) -> Decimal:
    """Converte valores para duas casas decimais de forma determinística."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def recover_legacy_exported_status(raw: Any) -> str:
    """Recover the transaction status from rows where older exports stored 'exported'."""
    if not isinstance(raw, dict):
        return "pending"

    nested_raw = raw.get("raw") if isinstance(raw.get("raw"), dict) else {}
    transaction = raw.get("transaction") if isinstance(raw.get("transaction"), dict) else {}
    nested_transaction = (
        nested_raw.get("transaction")
        if isinstance(nested_raw.get("transaction"), dict)
        else {}
    )
    for candidate in (
        raw.get("status"),
        transaction.get("status"),
        nested_transaction.get("status"),
    ):
        if candidate is None:
            continue
        status = str(candidate).strip().lower()
        if status and status != "exported":
            return status
    # Manual and derived transactions defaulted to pending before export status
    # was overloaded into the same column.
    return "pending"


def normalize_description(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.upper()
    text = re.sub(r"[^A-Z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class Transaction:
    id: str
    source: str
    account_id: str
    occurred_on: date
    description: str
    amount: Decimal
    currency: str = "BRL"
    original_amount: Decimal | None = None
    original_currency: str | None = None
    external_id: str | None = None
    source_category: str | None = None
    category: str | None = None
    expense_category: str | None = None
    transaction_category: str | None = None
    transaction_subcategory: str | None = None
    classification_origin: str | None = None
    kind: str = "unknown"
    status: str = "pending"
    excluded: bool = False
    parent_id: str | None = None
    superseded_by: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    occurred_at: str | None = None
    source_created_at: str | None = None
    source_updated_at: str | None = None
    source_category_id: str | None = None
    provider_code: str | None = None
    provider_id: str | None = None
    operation_type: str | None = None
    operation_type_additional_info: str | None = None
    payment_method: str | None = None
    payer_name: str | None = None
    receiver_name: str | None = None
    merchant_name: str | None = None
    merchant_business_name: str | None = None
    merchant_cnpj: str | None = None
    merchant_category: str | None = None
    installment_number: int | None = None
    total_installments: int | None = None
    total_amount: Decimal | None = None
    purchase_date: str | None = None
    exported_at: str | None = None
    export_hash: str | None = None
    source_deleted_at: str | None = None
    source_deletion_event_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "amount", money(self.amount))
        object.__setattr__(self, "currency", self.currency.upper())
        if self.original_amount is not None:
            object.__setattr__(self, "original_amount", money(self.original_amount))
        if self.original_currency is not None:
            object.__setattr__(self, "original_currency", self.original_currency.upper())
        if self.total_amount is not None:
            object.__setattr__(self, "total_amount", money(self.total_amount))

    @property
    def direction(self) -> str:
        return "credit" if self.amount >= 0 else "debit"

    @property
    def normalized_description(self) -> str:
        return normalize_description(self.description)

    @property
    def source_key(self) -> str:
        if self.external_id:
            return f"{self.source}:{self.external_id}"
        return transaction_fingerprint(self)

    @property
    def exportable(self) -> bool:
        return (
            not self.excluded
            and self.status not in {"consolidated", "split", "replaced"}
            and self.superseded_by is None
            and self.classification_origin in {"manual", "rule"}
            and bool(self.expense_category)
            and bool(self.transaction_category)
            and bool(self.transaction_subcategory)
            and self.source_deleted_at is None
            and normalize_description(self.category or "") != "AUTOTRANSFERENCIA"
        )


def transaction_fingerprint(transaction: Transaction) -> str:
    payload = "|".join(
        (
            transaction.source,
            transaction.account_id,
            transaction.occurred_on.isoformat(),
            f"{transaction.amount:.2f}",
            transaction.currency,
            transaction.normalized_description,
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _temporal_order_key(transaction: Transaction) -> tuple[date, datetime, str]:
    timestamp = datetime.min.replace(tzinfo=UTC)
    if transaction.occurred_at:
        try:
            parsed = datetime.fromisoformat(transaction.occurred_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            timestamp = parsed.astimezone(UTC)
        except (OverflowError, ValueError):
            pass
    return transaction.occurred_on, timestamp, transaction.id


def earliest_transaction(transactions: Iterable[Transaction]) -> Transaction:
    """Retorna o lançamento mais antigo pela data local e pelo horário original."""
    return min(transactions, key=_temporal_order_key)


def _derived_transaction(
    *,
    account_id: str,
    occurred_on: date,
    description: str,
    amount: Decimal,
    currency: str,
    category: str | None,
    kind: str,
    parent_id: str | None = None,
    raw: dict[str, Any] | None = None,
    occurred_at: str | None = None,
    purchase_date: str | None = None,
    source_created_at: str | None = None,
    source_updated_at: str | None = None,
) -> Transaction:
    return Transaction(
        id=str(uuid4()),
        source="derived",
        account_id=account_id,
        occurred_on=occurred_on,
        description=description,
        amount=amount,
        currency=currency,
        category=category,
        kind=kind,
        parent_id=parent_id,
        raw=raw or {},
        occurred_at=occurred_at,
        purchase_date=purchase_date,
        source_created_at=source_created_at,
        source_updated_at=source_updated_at,
    )


def join_transactions(
    transactions: Iterable[Transaction],
    *,
    description: str,
    category: str | None = None,
    reporting_amount: Decimal | int | float | str | None = None,
    reporting_currency: str | None = None,
) -> tuple[Transaction, tuple[Transaction, ...]]:
    items = tuple(transactions)
    if len(items) < 2:
        raise ValueError("É necessário selecionar pelo menos duas transações")
    if len({item.id for item in items}) != len(items):
        raise ValueError("A mesma transação não pode ser selecionada mais de uma vez")
    unavailable = [
        item.description
        for item in items
        if item.excluded or item.superseded_by or item.status in {"consolidated", "split", "replaced"}
    ]
    if unavailable:
        raise ValueError(
            "Existem transações desconsideradas ou já substituídas na seleção: "
            + ", ".join(unavailable)
        )
    currencies = {item.currency for item in items}
    if len(currencies) == 1:
        total = money(sum((item.amount for item in items), Decimal("0")))
        currency = next(iter(currencies))
    else:
        if reporting_amount is None or not reporting_currency:
            raise ValueError(
                "Informe o valor líquido e a moeda de referência para juntar transações sem conversão disponível"
            )
        total = money(reporting_amount)
        currency = reporting_currency

    breakdown = [
        {
            "id": item.id,
            "amount": str(item.original_amount if item.original_amount is not None else item.amount),
            "currency": item.original_currency or item.currency,
            "account_amount": str(item.amount),
            "account_currency": item.currency,
        }
        for item in items
    ]
    oldest = earliest_transaction(items)
    consolidated = _derived_transaction(
        account_id="multiple",
        occurred_on=oldest.occurred_on,
        description=description,
        amount=total,
        currency=currency,
        category=category,
        kind="consolidated",
        raw={"children": [item.id for item in items], "currency_breakdown": breakdown},
        occurred_at=oldest.occurred_at,
        purchase_date=oldest.purchase_date,
        source_created_at=oldest.source_created_at,
        source_updated_at=oldest.source_updated_at,
    )
    updated_children = tuple(
        replace(item, status="consolidated", excluded=True, parent_id=consolidated.id)
        for item in items
    )
    return consolidated, updated_children


@dataclass(frozen=True)
class SplitPart:
    description: str
    amount: Decimal
    category: str | None = None


def split_transaction(
    transaction: Transaction,
    parts: Iterable[SplitPart],
) -> tuple[Transaction, tuple[Transaction, ...]]:
    if transaction.excluded or transaction.superseded_by or transaction.status in {
        "consolidated",
        "split",
        "replaced",
    }:
        raise ValueError("A transação está desconsiderada ou já foi substituída")
    if transaction.amount == 0:
        raise ValueError("Uma transação de valor zero não pode ser separada")
    split_parts = tuple(parts)
    if len(split_parts) < 2:
        raise ValueError("É necessário informar pelo menos duas partes")
    total = money(sum((money(part.amount) for part in split_parts), Decimal("0")))
    if total != transaction.amount:
        raise ValueError(
            f"A soma das partes ({total}) precisa ser igual ao valor original ({transaction.amount})"
        )

    children = tuple(
        _derived_transaction(
            account_id=transaction.account_id,
            occurred_on=transaction.occurred_on,
            description=part.description,
            amount=part.amount,
            currency=transaction.currency,
            category=part.category,
            kind=transaction.kind,
            parent_id=transaction.id,
            raw={"parent": transaction.id},
            occurred_at=transaction.occurred_at,
            purchase_date=transaction.purchase_date,
            source_created_at=transaction.source_created_at,
            source_updated_at=transaction.source_updated_at,
        )
        for part in split_parts
    )
    updated_original = replace(transaction, status="split", excluded=True)
    return updated_original, children
