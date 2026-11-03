"""Shared merge rules for provider updates and user-owned decisions."""

from __future__ import annotations

from dataclasses import replace

from financial_interpreter.modules.finance.domain import Transaction


def preserve_local_transaction_decisions(
    existing: Transaction,
    incoming: Transaction,
) -> Transaction:
    """Keep the existing user decision while refreshing provider-owned data."""
    existing_is_local = existing.classification_origin in {"manual", "system"} or (
        existing.category is not None and existing.classification_origin is None
    )
    existing_has_local_lifecycle = (
        existing.classification_origin == "manual"
        or existing.excluded
        or existing.status in {"consolidated", "split", "replaced"}
        or existing.parent_id is not None
        or existing.superseded_by is not None
    )
    return replace(
        incoming,
        exported_at=incoming.exported_at or existing.exported_at,
        export_hash=incoming.export_hash or existing.export_hash,
        id=existing.id,
        source_category=(
            incoming.source_category or existing.source_category
            if existing_is_local
            else incoming.source_category
        ),
        category=existing.category if existing_is_local else incoming.category,
        expense_category=(
            existing.expense_category
            if existing_is_local
            else incoming.expense_category
        ),
        transaction_category=(
            existing.transaction_category
            if existing_is_local
            else incoming.transaction_category
        ),
        transaction_subcategory=(
            existing.transaction_subcategory
            if existing_is_local
            else incoming.transaction_subcategory
        ),
        classification_origin=(
            existing.classification_origin or "manual"
            if existing_is_local
            else incoming.classification_origin
        ),
        status=existing.status if existing_has_local_lifecycle else incoming.status,
        excluded=existing.excluded
        if existing_has_local_lifecycle
        else incoming.excluded,
        parent_id=existing.parent_id
        if existing_has_local_lifecycle
        else incoming.parent_id,
        superseded_by=(
            existing.superseded_by
            if existing_has_local_lifecycle
            else incoming.superseded_by
        ),
    )
