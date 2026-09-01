from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from financial_interpreter.domain import Transaction
from financial_interpreter.classification_rules import ClassificationRule
from financial_interpreter.manual_templates import ManualTemplate
from financial_interpreter.storage import TransactionStore


class StorageTests(unittest.TestCase):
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
            self.assertEqual(result[0].id, "legacy-id")
            self.assertEqual(result[0].source, "pluggy_api")
            self.assertEqual(result[0].category, "Alimentação")
            self.assertTrue(result[0].excluded)
            self.assertEqual(result[0].status, "excluded")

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
            self.assertEqual(result[0].id, "legacy-id")
            self.assertEqual(result[0].source, "pluggy_api")
            self.assertEqual(result[0].occurred_on, date(2026, 8, 30))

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
