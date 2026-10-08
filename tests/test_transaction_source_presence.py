from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.domain import Transaction
from financial_interpreter.modules.finance.sheet_export import (
    TransactionSheetExportService,
)
from financial_interpreter.modules.finance.transaction_health import (
    TransactionHealthService,
)
from financial_interpreter.modules.finance.transaction_source_presence import (
    TransactionSourcePresenceService,
)


class SheetsGatewayFake:
    def __init__(self):
        self.previewed_ids = []

    def export_hash(self, transaction):
        return "synthetic-hash"

    def preview_transactions(self, transactions):
        self.previewed_ids = [item.id for item in transactions]
        return {"previewed": len(self.previewed_ids)}

    def sync_transactions(self, transactions):
        return {"changes": {"inserted": [], "updated": [], "unchanged": []}}


def pluggy_transaction(external_id: str) -> Transaction:
    return Transaction(
        id=f"pluggy:{external_id}",
        source="pluggy_api",
        account_id="account-1",
        occurred_on=date(2026, 9, 4),
        description="Compra sintética",
        amount=Decimal("-35.00"),
        external_id=f"pluggy-api:{external_id}",
        classification_origin="manual",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
    )


def test_verified_pluggy_deletion_is_soft_reversible_and_not_a_financial_status(
    tmp_path,
):
    store = TransactionStore(tmp_path / "financial.sqlite3")
    item = pluggy_transaction("pluggy-id-1")
    store.upsert(item)
    service = TransactionSourcePresenceService(store)

    changed = service.apply_pluggy_deletion_event(
        [" pluggy-id-1 ", "pluggy-id-1"],
        currently_present_ids=[],
        event_id="event-delete-1",
    )

    deleted = store.get(item.id)
    assert changed == 1
    assert deleted.source_deleted_at is not None
    assert deleted.source_deletion_event_id == "event-delete-1"
    assert deleted.status == "pending"
    assert not deleted.exportable
    assert store.list() == []
    assert store.list(include_source_deleted=True) == [deleted]
    assert TransactionHealthService(store).summarize().transaction_count == 0
    sheets = SheetsGatewayFake()
    assert TransactionSheetExportService(store, sheets).preview() == {"previewed": 0}
    assert sheets.previewed_ids == []

    repeated = service.apply_pluggy_deletion_event(
        ["pluggy-id-1"],
        currently_present_ids=[],
        event_id="event-delete-2",
    )
    assert repeated == 0
    assert store.get(item.id).source_deletion_event_id == "event-delete-1"

    store.upsert(replace(deleted, source_deleted_at=None, source_deletion_event_id=None))

    restored = store.get(item.id)
    assert restored.source_deleted_at is None
    assert restored.source_deletion_event_id is None
    assert restored.classification_origin == "manual"
    assert restored.expense_category == "Despesas variáveis"
    assert store.list() == [restored]
    assert restored.exportable


def test_pluggy_deletion_event_does_not_mark_records_present_in_verified_fetch(tmp_path):
    store = TransactionStore(tmp_path / "financial.sqlite3")
    store.upsert(pluggy_transaction("still-present"))
    store.upsert(pluggy_transaction("missing"))

    changed = TransactionSourcePresenceService(store).apply_pluggy_deletion_event(
        ["still-present", "missing", "unknown"],
        currently_present_ids=["still-present"],
        event_id="event-delete",
    )

    assert changed == 1
    assert store.get("pluggy:still-present").source_deleted_at is None
    assert store.get("pluggy:missing").source_deleted_at is not None


def test_pluggy_deletion_requires_event_identity_and_only_updates_pluggy_rows(tmp_path):
    store = TransactionStore(tmp_path / "financial.sqlite3")
    manual = replace(pluggy_transaction("manual-id"), source="manual")
    store.upsert(manual)
    service = TransactionSourcePresenceService(store)

    with pytest.raises(ValueError, match="ID do evento"):
        service.apply_pluggy_deletion_event(
            ["manual-id"], currently_present_ids=[], event_id=" "
        )

    assert (
        store.mark_pluggy_transactions_deleted(["manual-id"], "event-delete") == 0
    )
    assert store.get(manual.id).source_deleted_at is None
