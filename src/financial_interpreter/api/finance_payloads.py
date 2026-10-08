"""Financial HTTP serialization; money stays decimal text at the API boundary."""

from dataclasses import replace
from typing import Any

from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.manual_templates import ManualTemplate

from ..connectors.google_sheets import GoogleSheetsClient

_NO_ALIAS_OVERRIDE = object()


def _sheet_sync_status(
    transaction: Transaction, account_alias: object = _NO_ALIAS_OVERRIDE
) -> str:
    if not transaction.exported_at or not transaction.export_hash:
        return "not_exported"

    raw = dict(transaction.raw)
    if account_alias is not _NO_ALIAS_OVERRIDE:
        if account_alias:
            raw["_account_alias"] = str(account_alias)
        else:
            raw.pop("_account_alias", None)
    current_hash = GoogleSheetsClient.export_hash(replace(transaction, raw=raw))
    return "synced" if current_hash == transaction.export_hash else "needs_update"


def _serialize(
    transaction: Transaction,
    *,
    account_alias: object = _NO_ALIAS_OVERRIDE,
) -> dict[str, Any]:
    return {
        "id": transaction.id,
        "source": transaction.source,
        "account_id": transaction.account_id,
        "date": transaction.occurred_on.isoformat(),
        "description": transaction.description,
        "amount": str(transaction.amount),
        "currency": transaction.currency,
        "original_amount": str(transaction.original_amount)
        if transaction.original_amount is not None
        else None,
        "original_currency": transaction.original_currency,
        "source_category": transaction.source_category,
        "category": transaction.category,
        "expense_category": transaction.expense_category,
        "transaction_category": transaction.transaction_category,
        "transaction_subcategory": transaction.transaction_subcategory,
        "classification_origin": transaction.classification_origin,
        "kind": transaction.kind,
        "status": transaction.status,
        "excluded": transaction.excluded,
        "parent_id": transaction.parent_id,
        "superseded_by": transaction.superseded_by,
        "occurred_at": transaction.occurred_at,
        "source_created_at": transaction.source_created_at,
        "source_updated_at": transaction.source_updated_at,
        "source_category_id": transaction.source_category_id,
        "provider_code": transaction.provider_code,
        "provider_id": transaction.provider_id,
        "operation_type": transaction.operation_type,
        "operation_type_additional_info": transaction.operation_type_additional_info,
        "payment_method": transaction.payment_method,
        "payer_name": transaction.payer_name,
        "receiver_name": transaction.receiver_name,
        "merchant_name": transaction.merchant_name,
        "merchant_business_name": transaction.merchant_business_name,
        "merchant_cnpj": transaction.merchant_cnpj,
        "merchant_category": transaction.merchant_category,
        "installment_number": transaction.installment_number,
        "total_installments": transaction.total_installments,
        "total_amount": (
            str(transaction.total_amount)
            if transaction.total_amount is not None
            else None
        ),
        "purchase_date": transaction.purchase_date,
        "exported_at": transaction.exported_at,
        "export_hash": transaction.export_hash,
        "source_deleted_at": transaction.source_deleted_at,
        "source_deletion_event_id": transaction.source_deletion_event_id,
        "exportable": transaction.exportable,
        "sheet_sync_status": _sheet_sync_status(transaction, account_alias),
    }


def _serialize_template(template: ManualTemplate) -> dict[str, Any]:
    return {
        "id": template.id,
        "name": template.name,
        "date": template.occurred_on.isoformat(),
        "description": template.description,
        "direction": template.direction,
        "account_id": template.account_id,
        "category": template.category,
        "enabled": template.enabled,
    }
