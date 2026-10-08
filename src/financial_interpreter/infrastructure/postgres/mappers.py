"""PostgreSQL row projections shared by financial repositories."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import fields
from typing import Any

from financial_interpreter.modules.finance.domain import (
    Transaction,
    recover_legacy_exported_status,
)

_ACCOUNT_FIELDS = (
    "account_id",
    "source",
    "item_id",
    "institution",
    "type",
    "subtype",
    "number",
    "api_name",
    "marketing_name",
    "currency",
    "alias",
    "raw",
)
ACCOUNT_SELECT_COLUMNS = (
    "account_id, source, item_id, institution, type, subtype, number, api_name, "
    "marketing_name, currency, alias, raw_json AS raw"
)

_TRANSACTION_FIELDS = tuple(field.name for field in fields(Transaction))
TRANSACTION_SELECT_COLUMNS = ", ".join(
    "raw_json AS raw" if field_name == "raw" else field_name
    for field_name in _TRANSACTION_FIELDS
)


def account_from_postgres_row(row: Sequence[Any]) -> dict[str, Any]:
    return dict(zip(_ACCOUNT_FIELDS, row, strict=True))


def transaction_from_postgres_row(row: Sequence[Any]) -> Transaction:
    values = dict(zip(_TRANSACTION_FIELDS, row, strict=True))
    raw = values["raw"]
    if isinstance(raw, str):
        values["raw"] = json.loads(raw)

    if values["status"] == "exported":
        values["status"] = recover_legacy_exported_status(values["raw"])

    return Transaction(**values)
