import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from financial_interpreter.connectors.sheet_history import HistoricalEntry
from financial_interpreter.infrastructure.sqlite_finance import TransactionStore
from financial_interpreter.modules.finance.classification_rules import (
    ClassificationRule,
)
from financial_interpreter.modules.finance.domain import Transaction, join_transactions
from financial_interpreter.modules.finance.manual_templates import ManualTemplate


class StorageTests(unittest.TestCase):
    def test_account_investment_balances_are_snapshotted_and_closed_when_removed(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            balance = {
                "investment_id": "pluggy-account:account-1:pocket",
                "item_id": "item-1",
                "name": "Cofrinho viagem",
                "type": "ACCOUNT_BALANCE",
                "subtype": "RESERVED_BALANCE",
                "balance": "250.00",
                "currency": "BRL",
                "investment_status": "ACTIVE",
                "raw": {
                    "snapshot_kind": "account_reported_balance",
                    "reported_kind": "reserved_balance",
                    "account_name": "Conta Nubank",
                },
            }
            store.save_investment_snapshots(
                [],
                account_investments=[balance],
                account_item_ids=["item-1"],
                captured_on=date(2026, 10, 6),
            )
            store.save_investment_snapshots(
                [],
                account_investments=[],
                account_item_ids=["item-1"],
                captured_on=date(2026, 10, 7),
            )

            snapshots = store.list_investment_snapshots()
            self.assertEqual(len(snapshots), 2)
            self.assertEqual(snapshots[-1]["balance"], "0")
            self.assertEqual(snapshots[-1]["investment_status"], "CLOSED")

    def test_legacy_exported_status_recovers_original_status_from_raw_payload(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            base = Transaction(
                id="legacy-posted",
                source="pluggy_api",
                account_id="a",
                occurred_on=date(2026, 8, 1),
                description="Compra",
                amount=Decimal(-10),
                status="exported",
                raw={"status": "POSTED"},
            )
            nested = replace(
                base,
                id="legacy-pending",
                description="Outra compra",
                raw={"transaction": {"status": "PENDING"}},
            )
            manual = replace(base, id="legacy-manual", source="manual", description="Compra manual", raw={})
            store.upsert_many([base, nested, manual])

            self.assertEqual(store.get(base.id).status, "posted")
            self.assertEqual(store.get(nested.id).status, "pending")
            self.assertEqual(store.get(manual.id).status, "pending")

    def test_nested_legacy_joins_recover_timing_once_with_backup(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "db.sqlite3"
            store = TransactionStore(path)
            first = Transaction(id="first", source="manual", account_id="a", occurred_on=date(2026, 8, 1),
                                occurred_at="2026-08-01T09:00:00-03:00", purchase_date="2026-07-31",
                                description="Compra", amount=Decimal("-100"))
            second = replace(first, id="second", description="Devolução", amount=Decimal("20"),
                             occurred_on=date(2026, 8, 2), occurred_at="2026-08-02T11:00:00-03:00")
            inner, originals = join_transactions([second, first], description="Primeira junção")
            third = replace(first, id="third", description="Outra devolução", amount=Decimal("10"),
                            occurred_on=date(2026, 8, 3), occurred_at="2026-08-03T11:00:00-03:00")
            outer, children = join_transactions([inner, third], description="Segunda junção")
            store.upsert_many([*originals, *children, outer])
            import sqlite3
            with sqlite3.connect(path) as conn:
                conn.execute("UPDATE transactions SET occurred_at = NULL, purchase_date = NULL WHERE source = 'derived'")
            with unittest.mock.patch.object(TransactionStore, "create_backup", wraps=store.create_backup) as backup:
                repaired = TransactionStore(path)
                self.assertEqual(backup.call_count, 1)
                self.assertEqual(repaired.get(inner.id).occurred_at, first.occurred_at)
                self.assertEqual(repaired.get(outer.id).occurred_at, first.occurred_at)
                self.assertEqual(repaired.get(outer.id).purchase_date, first.purchase_date)
                self.assertEqual(repaired._backfill_consolidated_temporal_data(), 0)
                self.assertEqual(backup.call_count, 1)

    def test_legacy_database_gets_a_backup_before_migration(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "db.sqlite3"
            import sqlite3

            with sqlite3.connect(path) as connection:
                connection.execute(
                    "CREATE TABLE transactions (id TEXT PRIMARY KEY, source TEXT NOT NULL, account_id TEXT NOT NULL, occurred_on TEXT NOT NULL, description TEXT NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL, source_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, status TEXT NOT NULL, excluded INTEGER NOT NULL, raw_json TEXT NOT NULL)"
                )
            TransactionStore(path)
            backup = Path(f"{path}.pre-migration.bak")
            self.assertTrue(backup.exists())
            self.assertGreater(backup.stat().st_size, 0)

    def test_historical_entries_are_idempotent_and_stale_components_are_removed(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            first = HistoricalEntry(
                source_document_id="workbook",
                source_sheet_id="sheet",
                source_sheet_name="Listas de itens",
                source_cell="E47",
                period="2026-01",
                date_precision="month",
                expense_category="Despesas variáveis",
                transaction_category="Habitação",
                transaction_subcategory="Cachorro",
                component_index=0,
                amount=Decimal(243),
                formula="=243+21.7",
                effective_cell_value=Decimal("264.7"),
            )
            second = HistoricalEntry(**{**first.__dict__, "component_index": 1, "amount": Decimal("21.7")})
            self.assertEqual(
                store.sync_historical_entries([first, second]),
                {"inserted": 2, "updated": 0, "removed": 0},
            )
            self.assertEqual(
                store.sync_historical_entries([first, second]),
                {"inserted": 0, "updated": 2, "removed": 0},
            )
            self.assertEqual(
                store.sync_historical_entries([first]),
                {"inserted": 0, "updated": 1, "removed": 1},
            )
            self.assertEqual(len(store.list_historical_entries("workbook")), 1)

    def test_account_alias_and_settings_are_persisted(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.save_account(
                {
                    "account_id": "uuid-1",
                    "source": "pluggy_api",
                    "api_name": "Conta corrente",
                    "alias": "Conta principal",
                }
            )
            store.save_account({"account_id": "uuid-1", "source": "pluggy_api", "api_name": "Atualizada"})
            self.assertEqual(store.list_accounts()[0]["alias"], "Conta principal")
            store.set_account_alias("uuid-1", "Minha conta")
            self.assertEqual(store.list_accounts()[0]["alias"], "Minha conta")
            store.set_setting("google_sheets_id", "sheet-id")
            store.set_setting("pluggy_client_secret", "[keychain]", is_secret=True)
            self.assertEqual(store.get_setting("google_sheets_id"), "sheet-id")
            self.assertTrue(store.list_settings()["pluggy_client_secret"]["is_secret"])

    def test_account_alias_does_not_change_account_order(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.save_account({"account_id": "second", "source": "pluggy_api", "api_name": "Zeta"})
            store.save_account({"account_id": "first", "source": "pluggy_api", "api_name": "Alfa"})

            store.set_account_alias("first", "Minha conta principal")

            self.assertEqual([item["account_id"] for item in store.list_accounts()], ["second", "first"])
    def test_manual_templates_are_persisted_and_deleted(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            template = ManualTemplate.create(
                name="PicPay benefício",
                occurred_on=date(2026, 8, 31),
                description="Compra no benefício",
                direction="debit",
                account_id="picpay-beneficio",
                category="Alimentação",
            )
            store.save_manual_template(template)

            self.assertEqual(store.list_manual_templates(), [template])
            self.assertTrue(store.delete_manual_template(template.id))
            self.assertEqual(store.list_manual_templates(), [])

    def test_classification_rules_are_persisted_and_deleted(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            rule = ClassificationRule.create(
                name="Supermercado",
                match_type="contains",
                pattern="Zaffari",
                expense_category="Despesas variáveis",
                transaction_category="Alimentação",
                transaction_subcategory="Supermercado",
            )
            store.save_rule(rule)

            self.assertEqual(store.list_rules(), [rule])
            self.assertTrue(store.delete_rule(rule.id))
            self.assertEqual(store.list_rules(), [])

    def test_upsert_is_repeatable(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            item = Transaction(
                id="tx-1",
                source="fixture",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Mercado",
                amount=Decimal("-42.50"),
            )
            store.upsert(item)
            store.upsert(item)

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].amount, Decimal("-42.50"))

    def test_transaction_tags_are_normalized_and_persisted(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            item = Transaction(
                id="tx-tags",
                source="fixture",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Mercado",
                amount=Decimal("-42.50"),
            )
            store.upsert(item)

            result = store.set_tags(item.id, [" Casa ", "recorrente", "casa", ""])

            self.assertEqual(result, ["Casa", "recorrente"])
            self.assertEqual(store.list_tags(item.id), ["Casa", "recorrente"])

    def test_same_source_fingerprint_does_not_create_duplicate(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            first = Transaction(
                id="tx-1",
                source="fixture",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Mercado",
                amount=Decimal("-42.50"),
            )
            same_source = Transaction(
                id="tx-new-from-source",
                source="fixture",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Mercado",
                amount=Decimal("-42.50"),
            )
            store.upsert(first)
            store.upsert(same_source)

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].id, "tx-1")

    def test_upsert_preserves_manual_category_during_resync(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            manual = Transaction(
                id="tx-1",
                source="meu_pluggy",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Transferência",
                amount=Decimal("-42.50"),
                external_id="source-1",
                category="Moradia",
            )
            automatic = Transaction(
                id="tx-from-resync",
                source="meu_pluggy",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Transferência",
                amount=Decimal("-42.50"),
                external_id="source-1",
                category="Autotransferência",
            )
            store.upsert(manual)
            store.upsert(automatic)

            self.assertEqual(store.list()[0].category, "Moradia")

    def test_upsert_preserves_manual_exclusion_during_resync(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            excluded = Transaction(
                id="tx-1",
                source="pluggy_api",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Compra original",
                amount=Decimal("-42.50"),
                external_id="source-1",
                excluded=True,
                status="excluded",
            )
            refreshed = Transaction(
                id="tx-from-resync",
                source="pluggy_api",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Compra atualizada pela API",
                amount=Decimal("-42.50"),
                external_id="source-1",
                status="posted",
            )

            store.upsert(excluded, preserve_local=False)
            store.upsert(refreshed)

            result = store.get("tx-1")
            self.assertEqual(result.description, "Compra atualizada pela API")
            self.assertTrue(result.excluded)
            self.assertEqual(result.status, "excluded")

    def test_upsert_preserves_join_and_split_lifecycle_during_resync(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            for status, parent_id in (("consolidated", "derived-join"), ("split", None)):
                with self.subTest(status=status):
                    original = Transaction(
                        id=f"tx-{status}",
                        source="pluggy_api",
                        account_id="account-1",
                        occurred_on=date(2026, 8, 29),
                        description="Compra original",
                        amount=Decimal("-42.50"),
                        external_id=f"source-{status}",
                        excluded=True,
                        status=status,
                        parent_id=parent_id,
                    )
                    refreshed = Transaction(
                        id=f"tx-from-resync-{status}",
                        source="pluggy_api",
                        account_id="account-1",
                        occurred_on=date(2026, 8, 29),
                        description="Compra atualizada pela API",
                        amount=Decimal("-42.50"),
                        external_id=f"source-{status}",
                        status="posted",
                    )

                    store.upsert(original, preserve_local=False)
                    store.upsert(refreshed)

                    result = store.get(f"tx-{status}")
                    self.assertTrue(result.excluded)
                    self.assertEqual(result.status, status)
                    self.assertEqual(result.parent_id, parent_id)

    def test_card_bill_payment_and_matching_outflow_are_system_excluded(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            payment = Transaction(
                id="card-payment",
                source="pluggy_api",
                account_id="nubank-credit",
                occurred_on=date(2026, 8, 5),
                description="Pagamento recebido",
                amount=Decimal("5232.28"),
                source_category="Credit card payment",
            )
            pix = Transaction(
                id="picpay-pix",
                source="pluggy_api",
                account_id="picpay",
                occurred_on=date(2026, 8, 5),
                description="PIX ENVIADO NU PAGAMENTOS S/A COM SALDO",
                amount=Decimal("-5232.28"),
            )
            store.upsert_many([payment, pix])

            self.assertEqual(store.exclude_system_card_bill_payments(), 2)
            for transaction_id in (payment.id, pix.id):
                item = store.get(transaction_id)
                self.assertTrue(item.excluded)
                self.assertEqual(item.status, "excluded")
                self.assertEqual(item.category, "Autotransferência")

    def test_existing_self_transfer_is_excluded_during_initialization(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "db.sqlite3"
            store = TransactionStore(database)
            store.upsert(
                Transaction(
                    id="self-transfer",
                    source="pluggy_api",
                    account_id="picpay",
                    occurred_on=date(2026, 7, 3),
                    description="PIX ENVIADO SOFIA RODRIGUES FERREIRA COM SALDO",
                    amount=Decimal("-10000"),
                    source_category="Same person transfer",
                )
            )

            migrated_store = TransactionStore(database)
            self.assertEqual(migrated_store.exclude_system_autotransfers(), 0)
            migrated = migrated_store.get("self-transfer")

            self.assertEqual(migrated.category, "Autotransferência")
            self.assertEqual(migrated.expense_category, "Autotransferências")
            self.assertEqual(migrated.transaction_category, "Autotransferências")
            self.assertEqual(migrated.transaction_subcategory, "Autotransferência")
            self.assertEqual(migrated.classification_origin, "system")
            self.assertTrue(migrated.excluded)
            self.assertEqual(migrated.status, "excluded")

    def test_backfill_excludes_previously_detected_autotransfer(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert(
                Transaction(
                    id="old-self-transfer",
                    source="pluggy_api",
                    account_id="picpay",
                    occurred_on=date(2026, 7, 3),
                    description="PIX ENVIADO SOFIA RODRIGUES FERREIRA COM SALDO",
                    amount=Decimal("-10000"),
                    category="Autotransferência",
                    classification_origin="system",
                    status="posted",
                )
            )

            self.assertEqual(store.exclude_system_autotransfers(), 1)
            updated = store.get("old-self-transfer")
            self.assertTrue(updated.excluded)
            self.assertEqual(updated.status, "excluded")
            self.assertEqual(updated.expense_category, "Autotransferências")

    def test_backfill_classifies_already_excluded_autotransfer(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert(
                Transaction(
                    id="already-excluded-self-transfer",
                    source="pluggy_api",
                    account_id="picpay",
                    occurred_on=date(2026, 7, 3),
                    description="PIX RECEBIDO SOFIA RODRIGUES FERREIRA",
                    amount=Decimal("10000"),
                    category="Autotransferência",
                    classification_origin="system",
                    excluded=True,
                    status="excluded",
                )
            )

            self.assertEqual(store.exclude_system_autotransfers(), 1)
            updated = store.get("already-excluded-self-transfer")
            self.assertEqual(updated.expense_category, "Autotransferências")
            self.assertEqual(updated.transaction_category, "Autotransferências")
            self.assertEqual(updated.transaction_subcategory, "Autotransferência")

    def test_period_filter(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            for day in (28, 29, 30):
                store.upsert(
                    Transaction(
                        id=f"tx-{day}",
                        source="fixture",
                        account_id="account-1",
                        occurred_on=date(2026, 8, day),
                        description="Movimento",
                        amount=Decimal("-1.00"),
                    )
                )

            result = store.list(date(2026, 8, 29), date(2026, 8, 29))
            self.assertEqual([item.id for item in result], ["tx-29"])

    def test_reconciled_api_record_reuses_matching_legacy_id_and_state(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            legacy = Transaction(
                id="legacy-id",
                source="meu_pluggy",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Mercado Central",
                amount=Decimal("-42.50"),
                category="Alimentação",
                excluded=True,
                status="excluded",
            )
            api = Transaction(
                id="api-id",
                source="pluggy_api",
                account_id="account-1",
                occurred_on=date(2026, 8, 29),
                description="Mercado Central",
                amount=Decimal("-42.50"),
                external_id="pluggy-api:transaction-1",
            )
            store.upsert(legacy)
            store.upsert_many_reconciled([api], legacy_sources=("meu_pluggy",))

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].id, "api-id")
            self.assertEqual(result[0].source, "pluggy_api")
            self.assertEqual(result[0].category, "Alimentação")
            self.assertTrue(result[0].excluded)
            self.assertEqual(result[0].status, "excluded")
            legacy_copy = store.get("legacy-id")
            self.assertEqual(legacy_copy.status, "replaced")
            self.assertEqual(legacy_copy.superseded_by, "api-id")

    def test_reconciled_api_record_accepts_one_day_timezone_difference(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            legacy = Transaction(
                id="legacy-id",
                source="meu_pluggy",
                account_id="legacy-account",
                occurred_on=date(2026, 8, 29),
                description="Transferência Recebida | Mercado Central",
                amount=Decimal("-42.50"),
            )
            api = Transaction(
                id="api-id",
                source="pluggy_api",
                account_id="api-account",
                occurred_on=date(2026, 8, 30),
                description="Mercado Central",
                amount=Decimal("-42.50"),
                external_id="pluggy-api:transaction-1",
            )
            store.upsert(legacy)
            store.upsert_many_reconciled([api], legacy_sources=("meu_pluggy",))

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].id, "api-id")
            self.assertEqual(result[0].source, "pluggy_api")
            self.assertEqual(result[0].occurred_on, date(2026, 8, 30))
            self.assertEqual(store.get("legacy-id").status, "replaced")

    def test_reconciled_api_record_prioritizes_exact_description_over_ambiguous_tokens(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert(
                Transaction(
                    id="legacy-emanuelle",
                    source="meu_pluggy",
                    account_id="legacy-account",
                    occurred_on=date(2026, 8, 29),
                    description="Transferência enviada|EMANUELLE RODRIGUES REICHERT",
                    amount=Decimal("-100.00"),
                )
            )
            store.upsert(
                Transaction(
                    id="legacy-fatima",
                    source="meu_pluggy",
                    account_id="legacy-account",
                    occurred_on=date(2026, 8, 29),
                    description="Transferência enviada|FATIMA REGINA RODRIGUES",
                    amount=Decimal("-100.00"),
                )
            )
            api = Transaction(
                id="api-fatima",
                source="pluggy_api",
                account_id="api-account",
                occurred_on=date(2026, 8, 30),
                description="Transferência enviada|FATIMA REGINA RODRIGUES",
                amount=Decimal("-100.00"),
                external_id="pluggy-api:fatima",
            )

            store.upsert_many_reconciled([api], legacy_sources=("meu_pluggy",))

            result = sorted(store.list(), key=lambda item: item.id)
            self.assertEqual(len(result), 2)
            self.assertEqual(
                {(item.source, item.description) for item in result},
                {
                    ("meu_pluggy", "Transferência enviada|EMANUELLE RODRIGUES REICHERT"),
                    ("pluggy_api", "Transferência enviada|FATIMA REGINA RODRIGUES"),
                },
            )

    def test_reconciled_api_record_removes_existing_timezone_copy_when_synced_again(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            legacy = Transaction(
                id="legacy-id",
                source="meu_pluggy",
                account_id="legacy-account",
                occurred_on=date(2026, 8, 29),
                description="Mercado Central",
                amount=Decimal("-42.50"),
            )
            api = Transaction(
                id="api-id",
                source="pluggy_api",
                account_id="api-account",
                occurred_on=date(2026, 8, 30),
                description="Mercado Central",
                amount=Decimal("-42.50"),
                external_id="pluggy-api:transaction-1",
            )
            store.upsert(legacy)
            store.upsert(api)

            store.upsert_many_reconciled([api], legacy_sources=("meu_pluggy",))

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].id, "api-id")
            self.assertEqual(result[0].source, "pluggy_api")
            self.assertEqual(store.get("legacy-id").status, "replaced")

    def test_reconciled_api_record_matches_exact_copy_even_if_collector_kind_differs(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            store.upsert(
                Transaction(
                    id="legacy-id",
                    source="meu_pluggy",
                    account_id="legacy-account",
                    occurred_on=date(2026, 8, 29),
                    description="Zenklub.Com.Br",
                    amount=Decimal("-70.00"),
                    kind="cash",
                )
            )
            api = Transaction(
                id="api-id",
                source="pluggy_api",
                account_id="api-account",
                occurred_on=date(2026, 8, 30),
                description="Zenklub.Com.Br",
                amount=Decimal("-70.00"),
                external_id="pluggy-api:zenklub",
                kind="card",
            )

            store.upsert_many_reconciled([api], legacy_sources=("meu_pluggy",))

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].source, "pluggy_api")

    def test_fallback_does_not_reinsert_existing_primary_copy(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            api = Transaction(
                id="api-id",
                source="pluggy_api",
                account_id="api-account",
                occurred_on=date(2026, 8, 30),
                description="Mercado Central",
                amount=Decimal("-42.50"),
                external_id="pluggy-api:transaction-1",
            )
            fallback = Transaction(
                id="fallback-id",
                source="meu_pluggy",
                account_id="fallback-account",
                occurred_on=date(2026, 8, 29),
                description="Mercado Central",
                amount=Decimal("-42.50"),
                external_id="meu-pluggy:transaction-1",
            )
            store.upsert(api)

            store.upsert_many_fallback([fallback], primary_sources=("pluggy_api",))

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].id, "api-id")

    def test_reconciled_api_record_removes_legacy_copy_after_api_was_already_synced(self):
        with TemporaryDirectory() as directory:
            store = TransactionStore(Path(directory) / "db.sqlite3")
            legacy = Transaction(
                id="legacy-id",
                source="meu_pluggy",
                account_id="legacy-account",
                occurred_on=date(2026, 8, 29),
                description="Transferência Recebida | Mercado Central",
                amount=Decimal("-42.50"),
                category="Alimentação",
                excluded=True,
                status="excluded",
            )
            api = Transaction(
                id="api-id",
                source="pluggy_api",
                account_id="api-account",
                occurred_on=date(2026, 8, 30),
                description="Mercado Central",
                amount=Decimal("-42.50"),
                external_id="pluggy-api:transaction-1",
            )
            store.upsert(legacy)
            store.upsert(api)
            store.upsert_many_reconciled([api], legacy_sources=("meu_pluggy",))

            result = store.list()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].id, "api-id")
            self.assertEqual(result[0].category, "Alimentação")
            self.assertTrue(result[0].excluded)
            self.assertEqual(result[0].status, "excluded")
            self.assertEqual(store.get("legacy-id").status, "replaced")
