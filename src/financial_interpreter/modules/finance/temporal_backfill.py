from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace

from financial_interpreter.modules.finance.domain import (
    Transaction,
    earliest_transaction,
)

_TEMPORAL_FIELDS = (
    "occurred_on",
    "occurred_at",
    "purchase_date",
    "source_created_at",
    "source_updated_at",
)


def reconcile_derived_temporal_fields(
    transactions: Iterable[Transaction],
) -> list[Transaction]:
    """Return derived rows whose dates should follow their source transactions."""
    by_id = {item.id: item for item in transactions}
    children: dict[str, list[Transaction]] = defaultdict(list)
    for item in by_id.values():
        if item.parent_id and item.status == "consolidated":
            children[item.parent_id].append(item)

    resolved: dict[str, Transaction] = {}

    def resolve(item: Transaction, visiting: frozenset[str]) -> Transaction:
        if item.id in resolved:
            return resolved[item.id]
        if item.id in visiting:
            return item
        split_parent = item.raw.get("parent")
        if (
            item.source == "derived"
            and isinstance(split_parent, str)
            and split_parent in by_id
        ):
            parent = resolve(by_id[split_parent], visiting | {item.id})
            item = replace(
                item,
                **{name: getattr(parent, name) for name in _TEMPORAL_FIELDS},
            )
        elif item.source == "derived" and item.kind == "consolidated":
            originals = children.get(item.id, [])
            if originals:
                oldest = earliest_transaction(
                    resolve(child, visiting | {item.id}) for child in originals
                )
                item = replace(
                    item,
                    **{name: getattr(oldest, name) for name in _TEMPORAL_FIELDS},
                )
        resolved[item.id] = item
        return item

    updates = []
    for item in by_id.values():
        if item.source != "derived" or (
            item.kind != "consolidated" and not item.raw.get("parent")
        ):
            continue
        fixed = resolve(item, frozenset())
        if any(
            getattr(item, name) != getattr(fixed, name) for name in _TEMPORAL_FIELDS
        ):
            updates.append(fixed)
    return updates
