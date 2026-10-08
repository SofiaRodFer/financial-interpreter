from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from financial_interpreter.modules.finance.domain import normalize_description

CategoryCatalog = Mapping[str, Mapping[str, Sequence[str]]]
CategoryPath = tuple[str, str, str]


def resolve_manual_category_path(
    category_catalog: CategoryCatalog,
    value: str | None,
) -> CategoryPath | None:
    """Resolves current full paths and older category-leaf labels."""
    if not value or not value.strip():
        return None
    raw_value = value.strip()
    try:
        decoded = json.loads(raw_value)
    except json.JSONDecodeError:
        decoded = None
    if (
        isinstance(decoded, list)
        and len(decoded) == 3
        and all(isinstance(part, str) for part in decoded)
        and _is_valid_path(category_catalog, *decoded)
    ):
        return tuple(decoded)

    normalized_value = normalize_description(raw_value)
    for expense_category, groups in category_catalog.items():
        for transaction_category, subcategories in groups.items():
            for subcategory in subcategories:
                if normalize_description(subcategory) == normalized_value:
                    return expense_category, transaction_category, subcategory
    return None


def _is_valid_path(
    category_catalog: CategoryCatalog,
    expense_category: str,
    transaction_category: str,
    transaction_subcategory: str,
) -> bool:
    subcategories = category_catalog.get(expense_category, {}).get(
        transaction_category
    )
    return subcategories is not None and transaction_subcategory in subcategories
