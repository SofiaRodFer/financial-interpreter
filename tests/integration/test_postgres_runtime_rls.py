from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from datetime import UTC, date
from datetime import datetime as DateTime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from dotenv import dotenv_values
from fastapi import HTTPException

from financial_interpreter.api.app import create_app
from financial_interpreter.bootstrap.settings import Settings
from financial_interpreter.connectors.google_sheets import GoogleSheetsClient
from financial_interpreter.connectors.sheet_history import (
    HistoricalEntry,
    HistoryParseResult,
)
from financial_interpreter.infrastructure.keychain import MemorySecretStore
from financial_interpreter.infrastructure.postgres.account_alias import (
    PostgresAccountAliasRepository,
)
from financial_interpreter.infrastructure.postgres.account_persistence import (
    PostgresAccountPersistenceRepository,
)
from financial_interpreter.infrastructure.postgres.bradesco_import import (
    PostgresBradescoTransactionImportRepository,
)
from financial_interpreter.infrastructure.postgres.csv_import import (
    PostgresCSVTransactionImportRepository,
)
from financial_interpreter.infrastructure.postgres.finance_service_factory import (
    PostgresFinanceServiceFactory,
)
from financial_interpreter.infrastructure.postgres.manual_templates import (
    PostgresManualTemplateRepository,
)
from financial_interpreter.infrastructure.postgres.manual_transactions import (
    PostgresManualTransactionRepository,
)
from financial_interpreter.infrastructure.postgres.session import PostgresDatabase
from financial_interpreter.infrastructure.postgres.sheet_history_import import (
    PostgresHistoricalSheetImportRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_analysis import (
    PostgresTransactionAnalysisRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_composition import (
    PostgresTransactionCompositionRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_decisions import (
    PostgresTransactionDecisionRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_listing import (
    PostgresTransactionListingRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_rules import (
    PostgresTransactionRuleRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_sheet_export import (
    PostgresTransactionSheetExportRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_sync import (
    PostgresTransactionSyncRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_tags import (
    PostgresTransactionTagRepository,
)
from financial_interpreter.infrastructure.postgres.transaction_writes import (
    PostgresTransactionWriteRepository,
)
from financial_interpreter.modules.authentication import AuthenticatedPrincipal
from financial_interpreter.modules.finance.account_alias import AccountAliasService
from financial_interpreter.modules.finance.category_catalog import load_category_catalog
from financial_interpreter.modules.finance.category_path import (
    resolve_manual_category_path,
)
from financial_interpreter.modules.finance.classification import (
    TransactionClassificationService,
)
from financial_interpreter.modules.finance.classification_rules import RuleCondition
from financial_interpreter.modules.finance.csv_import import (
    CSVImportFile,
    TransactionCSVImportService,
)
from financial_interpreter.modules.finance.domain import SplitPart, Transaction
from financial_interpreter.modules.finance.exclusion_rule_management import (
    ExclusionRuleManagementService,
)
from financial_interpreter.modules.finance.manual_template_management import (
    ManualTemplateManagementService,
)
from financial_interpreter.modules.finance.manual_transaction import (
    ManualTransactionService,
)
from financial_interpreter.modules.finance.rule_application import (
    TransactionRuleApplicationService,
)
from financial_interpreter.modules.finance.rule_management import (
    ClassificationRuleManagementService,
)
from financial_interpreter.modules.finance.rule_reapplication import (
    TransactionRuleReapplicationService,
)
from financial_interpreter.modules.finance.sheet_export import (
    TransactionSheetExportService,
)
from financial_interpreter.modules.finance.sheet_history_import import (
    GoogleSheetHistoryImportService,
)
from financial_interpreter.modules.finance.transaction_analysis import (
    TransactionAnalysisService,
)
from financial_interpreter.modules.finance.transaction_composition import (
    TransactionCompositionService,
)
from financial_interpreter.modules.finance.transaction_detail import (
    TransactionDetailNotFound,
    TransactionDetailService,
)
from financial_interpreter.modules.finance.transaction_lifecycle import (
    TransactionLifecycleService,
)
from financial_interpreter.modules.finance.transaction_source_presence import (
    TransactionSourcePresenceService,
)
from financial_interpreter.modules.finance.transaction_sync import (
    TransactionSyncService,
)
from financial_interpreter.modules.finance.transaction_tags import (
    TransactionTagService,
    TransactionTagsNotFound,
    TransactionTagsValidationError,
)
from financial_interpreter.modules.settings_management import SettingsManagementService

pytestmark = pytest.mark.integration

OWNER_A = UUID("a0a1a2a3-a4a5-46a7-88a9-000000000001")
OWNER_B = UUID("b0b1b2b3-b4b5-46b7-88a9-000000000002")


class _RollbackProbe(Exception):
    """Forces the integration probe to roll back its synthetic row."""


def _configured_dsn(name: str) -> str | None:
    value = os.environ.get(name)
    if value:
        return value

    env_file = os.environ.get("FINANCIAL_INTERPRETER_ENV_FILE", ".env")
    return dotenv_values(env_file).get(name) or None


@pytest.mark.parametrize(
    ("dsn_variable", "domain"),
    [
        ("FINANCE_POSTGRES_TEST_DSN", "finance"),
        ("DOCUMENTS_POSTGRES_TEST_DSN", "documents"),
    ],
)
def test_runtime_role_observes_owner_rls_and_rolls_back_synthetic_row(
    dsn_variable: str,
    domain: str,
):
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn(dsn_variable)
    if not connection_string:
        pytest.skip(f"{dsn_variable} is not configured")

    database = PostgresDatabase(connection_string)
    probe_id = f"fi-rls-probe-{uuid4().hex}"

    try:
        with database.owner_transaction(OWNER_A) as connection:
            effective_role, session_role = connection.execute(
                "SELECT current_user, session_user"
            ).fetchone()
            assert effective_role == "fi_app"
            assert session_role != "postgres"

            role_flags = connection.execute(
                """
                SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                       rolreplication, rolbypassrls
                FROM pg_catalog.pg_roles
                WHERE rolname = current_user
                """
            ).fetchone()
            assert role_flags == (False, False, False, False, False, False)
            runtime_flags = connection.execute(
                """
                SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                       rolreplication, rolbypassrls, rolinherit
                FROM pg_catalog.pg_roles
                WHERE rolname = session_user
                """
            ).fetchone()
            assert runtime_flags == (True, False, False, False, False, False, False)

            if domain == "finance":
                connection.execute(
                    """
                    INSERT INTO finance.transactions (
                        owner_id, id, source, account_id, occurred_on,
                        description, amount, currency, source_key, kind, status
                    ) VALUES (%s, %s, 'pluggy_api', 'synthetic-account',
                              DATE '2026-10-06', 'synthetic RLS probe',
                              12.34, 'BRL', %s, 'debit', 'posted')
                    """,
                    (OWNER_A, probe_id, probe_id),
                )
                table, key_column, value_column = (
                    "finance.transactions",
                    "id",
                    "amount",
                )
            else:
                connection.execute(
                    """
                    INSERT INTO docstore.document_blobs (
                        owner_id, id, sha256, size_bytes, detected_mime,
                        storage_key, created_at
                    ) VALUES (%s, %s, %s, 1, 'application/pdf', %s,
                              '2026-10-06T00:00:00Z')
                    """,
                    (OWNER_A, probe_id, uuid4().hex * 2, probe_id),
                )
                table, key_column, value_column = (
                    "docstore.document_blobs",
                    "id",
                    "detected_mime",
                )

            connection.execute(
                "SELECT set_config('app.owner_id', %s, true)",
                (str(OWNER_B),),
            )
            assert (
                connection.execute(
                    f"SELECT count(*) FROM {table} WHERE {key_column} = %s",
                    (probe_id,),
                ).fetchone()[0]
                == 0
            )
            assert (
                connection.execute(
                    f"UPDATE {table} SET {value_column} = {value_column} "
                    f"WHERE {key_column} = %s",
                    (probe_id,),
                ).rowcount
                == 0
            )
            assert (
                connection.execute(
                    f"DELETE FROM {table} WHERE {key_column} = %s",
                    (probe_id,),
                ).rowcount
                == 0
            )

            connection.execute(
                "SELECT set_config('app.owner_id', %s, true)",
                (str(OWNER_A),),
            )
            owner_value = connection.execute(
                f"SELECT {value_column} FROM {table} WHERE {key_column} = %s",
                (probe_id,),
            ).fetchone()[0]
            assert owner_value == (
                Decimal("12.34") if domain == "finance" else "application/pdf"
            )
            raise _RollbackProbe
    except _RollbackProbe:
        pass

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                f"SELECT count(*) FROM {table} WHERE {key_column} = %s",
                (probe_id,),
            ).fetchone()[0]
            == 0
        )


def test_account_alias_use_case_runs_on_postgres_and_scopes_by_owner():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    account_id = f"fi-alias-probe-{uuid4().hex}"
    repository = PostgresAccountAliasRepository(database, OWNER_A)
    service = AccountAliasService(repository)

    try:
        account = service.update(account_id, "  Conta sintética  ")
        assert account["account_id"] == account_id
        assert account["source"] == "local"
        assert account["alias"] == "Conta sintética"
        assert account["raw"] == {}

        other_owner_repository = PostgresAccountAliasRepository(database, OWNER_B)
        assert other_owner_repository.get_account(account_id) is None

        account = service.update(account_id, "   ")
        assert account["alias"] is None
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )


def test_transaction_listing_service_reads_postgres_with_sqlite_compatible_filters():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    account_id = f"fi-list-account-{uuid4().hex}"
    csv_api_account_id = f"fi-list-csv-api-account-{uuid4().hex}"
    manual_api_account_id = f"fi-list-manual-api-account-{uuid4().hex}"
    sync_api_owner_id = uuid4()
    sync_api_account_id = f"fi-list-sync-api-account-{uuid4().hex}"
    transaction_ids = [f"fi-list-{index}-{uuid4().hex}" for index in range(7)]
    classification_rule_ids: list[str] = []
    exclusion_rule_ids: list[str] = []
    composition_ids: list[str] = []
    manual_template_ids: list[str] = []
    date_in_range = date(2026, 2, 1)
    entries = [
        (
            date_in_range,
            "Early transaction",
            "10.10",
            "pending",
            "09:00:00",
            None,
            "{}",
        ),
        (
            date_in_range,
            "Consolidated transaction",
            "20.20",
            "consolidated",
            "10:00:00",
            None,
            "{}",
        ),
        (date_in_range, "Split transaction", "30.30", "split", "11:00:00", None, "{}"),
        (
            date_in_range,
            "Legacy exported transaction",
            "40.40",
            "exported",
            "12:00:00",
            None,
            '{"status":"pending"}',
        ),
        (
            date_in_range,
            "Replaced transaction",
            "50.50",
            "replaced",
            "13:00:00",
            None,
            "{}",
        ),
        (
            date_in_range,
            "Source deleted transaction",
            "60.60",
            "pending",
            "14:00:00",
            "2026-02-02T00:00:00Z",
            "{}",
        ),
        (
            date(2026, 2, 2),
            "Outside date range",
            "70.70",
            "pending",
            "09:00:00",
            None,
            "{}",
        ),
    ]
    repository = PostgresTransactionListingRepository(database, OWNER_A)
    AccountAliasService(PostgresAccountAliasRepository(database, OWNER_A)).update(
        account_id, "Conta de teste"
    )

    sync_result = SimpleNamespace(
        status="synchronized",
        records=[
            {
                "id": f"fi-api-sync-record-{uuid4().hex}",
                "external_id": f"pluggy-api:{uuid4().hex}",
                "date": date_in_range.isoformat(),
                "description": "Sincronização API sintética",
                "amount": "15.25",
                "direction": "debit",
                "kind": "debit",
                "account_id": sync_api_account_id,
            }
        ],
        message="Sincronização sintética",
        accounts=[
            {
                "account_id": sync_api_account_id,
                "source": "pluggy_api",
                "item_id": "fi-api-sync-item-synthetic",
                "institution": "Banco sintético",
                "api_name": "Conta Pluggy sintética",
                "currency": "BRL",
            }
        ],
    )

    class SyntheticPluggyConnector:
        async def sync(self):
            return sync_result

    try:
        with database.owner_transaction(OWNER_A) as connection:
            connection.cursor().executemany(
                """
                INSERT INTO finance.transactions (
                    owner_id, id, source, account_id, occurred_on, description,
                    amount, currency, source_key, raw_json, kind, status,
                    occurred_at, source_deleted_at
                ) VALUES (
                    %s, %s, 'pluggy_api', %s, %s, %s, %s, 'BRL', %s,
                    %s::jsonb, 'card', %s, %s, %s
                )
                """,
                [
                    (
                        OWNER_A,
                        transaction_id,
                        account_id,
                        occurred_on,
                        description,
                        amount,
                        transaction_id,
                        raw_json,
                        status,
                        f"{occurred_on.isoformat()}T{occurred_at}Z",
                        source_deleted_at,
                    )
                    for transaction_id, (
                        occurred_on,
                        description,
                        amount,
                        status,
                        occurred_at,
                        source_deleted_at,
                        raw_json,
                    ) in zip(transaction_ids, entries, strict=True)
                ],
            )

        visible = repository.list(date_in_range, date_in_range)
        assert [item.id for item in visible] == [
            transaction_ids[0],
            transaction_ids[1],
            transaction_ids[2],
            transaction_ids[3],
        ]
        assert visible[0].amount == Decimal("10.10")
        assert visible[3].amount == Decimal("40.40")
        assert visible[3].status == "pending"

        all_rows = repository.list(
            date_in_range,
            date_in_range,
            include_replaced=True,
            include_source_deleted=True,
        )
        assert [item.id for item in all_rows] == transaction_ids[:6]

        category_catalog = load_category_catalog()
        finance_service_factory = PostgresFinanceServiceFactory(
            database,
            category_catalog,
        )
        listed = finance_service_factory.transaction_listing(
            AuthenticatedPrincipal(OWNER_A)
        ).list_transactions(
            date_in_range,
            date_in_range,
            include_suggestions=False,
        )
        assert [item.transaction.id for item in listed] == [
            transaction_ids[0],
            transaction_ids[3],
        ]
        assert listed[0].account_alias == "Conta de teste"
        assert listed[0].account_exists is True

        with TemporaryDirectory() as app_data_dir:
            settings = Settings(database_path=Path(app_data_dir) / "synthetic.sqlite3")
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                api = create_app(
                    secret_store=MemorySecretStore(),
                    auth_verifier=object(),
                    finance_service_factory=finance_service_factory,
                    pluggy_connector=SyntheticPluggyConnector(),
                )
            health_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/health"
            )
            owner_health = health_endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
                )
            )
            other_health = health_endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(uuid4()))
                )
            )
            assert owner_health["transactions"] == 5
            assert owner_health["pending"] == 3
            assert owner_health["exportable"] == 0
            assert other_health["transactions"] == 0
            assert other_health["pending"] == 0
            assert other_health["exportable"] == 0

            endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/transactions"
            )
            response = endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
                ),
                start=date_in_range,
                end=date_in_range,
                include_suggestions=False,
            )
            assert [item["id"] for item in response["items"]] == [
                transaction_ids[0],
                transaction_ids[3],
            ]
            assert response["items"][0]["amount"] == "10.10"

            accounts_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/accounts"
            )
            accounts_response = accounts_endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
                )
            )
            assert [item["account_id"] for item in accounts_response["items"]] == [
                account_id
            ]
            other_accounts_response = accounts_endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                )
            )
            assert other_accounts_response == {"items": []}

            analysis_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/analysis"
                and "GET" in (getattr(route, "methods", None) or set())
            )
            analysis_response = analysis_endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
                ),
                start=date_in_range,
                end=date_in_range,
                compare_start=None,
                compare_end=None,
            )
            assert (
                analysis_response["current"]["summary"]["income_total"] == "50.50"
            )
            other_analysis_response = analysis_endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                ),
                start=date_in_range,
                end=date_in_range,
                compare_start=None,
                compare_end=None,
            )
            assert (
                other_analysis_response["current"]["summary"]["transaction_count"]
                == 0
            )

            class SyntheticCSVUpload:
                filename = "api-sintetico.csv"

                async def read(self) -> bytes:
                    return (
                        "Data;Descrição;Valor;Tipo;Conta\n"
                        f"01/02/2026;Importação API sintética;12,34;débito;"
                        f"{csv_api_account_id}\n"
                    ).encode()

            csv_import_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/import/csv/files"
                and "POST" in (getattr(route, "methods", None) or set())
            )
            csv_import_response = asyncio.run(
                csv_import_endpoint(
                    request=SimpleNamespace(
                        state=SimpleNamespace(
                            principal=AuthenticatedPrincipal(OWNER_A)
                        )
                    ),
                    files=[SyntheticCSVUpload()],
                )
            )
            assert csv_import_response["status"] == "imported"
            assert csv_import_response["count"] == 1
            imported_csv = [
                item
                for item in PostgresTransactionListingRepository(
                    database, OWNER_A
                ).list(date_in_range, date_in_range)
                if item.account_id == csv_api_account_id
            ]
            assert len(imported_csv) == 1
            assert imported_csv[0].amount == Decimal("-12.34")
            assert imported_csv[0].source == "csv"
            assert not [
                item
                for item in PostgresTransactionListingRepository(
                    database, OWNER_B
                ).list(date_in_range, date_in_range)
                if item.account_id == csv_api_account_id
            ]

            detail_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/transactions/{transaction_id}"
            )
            detail = detail_endpoint(
                transaction_ids[0],
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
                ),
            )
            assert detail["transaction"]["id"] == transaction_ids[0]
            assert detail["account"]["alias"] == "Conta de teste"
            assert detail["transaction"]["tags"] == []

            alias_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/accounts/{account_id}/alias"
            )
            alias_result = alias_endpoint(
                account_id,
                SimpleNamespace(alias="Conta atualizada pela API"),
                http_request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
                ),
            )
            assert alias_result["alias"] == "Conta atualizada pela API"

            tags_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None) == "/api/transactions/{transaction_id}/tags"
            )
            tag_result = tags_endpoint(
                transaction_ids[0],
                SimpleNamespace(tags=["síntese", "revisada"]),
                http_request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
                ),
            )
            assert tag_result == {"tags": ["revisada", "síntese"]}
            with pytest.raises(HTTPException) as tag_not_found:
                tags_endpoint(
                    transaction_ids[0],
                    SimpleNamespace(tags=["não autorizada"]),
                    http_request=SimpleNamespace(
                        state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                    ),
                )
            assert tag_not_found.value.status_code == 404

            with pytest.raises(HTTPException) as not_found:
                detail_endpoint(
                    transaction_ids[0],
                    request=SimpleNamespace(
                        state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                    ),
                )
            assert getattr(not_found.value, "status_code", None) == 404

            expense_category, transaction_groups = next(iter(category_catalog.items()))
            transaction_category, subcategories = next(iter(transaction_groups.items()))
            subcategory = subcategories[0]
            owner_request = SimpleNamespace(
                state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_A))
            )
            classification_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None)
                == "/api/transactions/{transaction_id}/classification"
            )
            classified = classification_endpoint(
                transaction_ids[0],
                SimpleNamespace(
                    expense_category=expense_category,
                    transaction_category=transaction_category,
                    transaction_subcategory=subcategory,
                ),
                http_request=owner_request,
            )
            assert classified["expense_category"] == expense_category
            assert classified["transaction_subcategory"] == subcategory
            assert classified["classification_origin"] == "manual"

            with pytest.raises(HTTPException) as classification_not_found:
                classification_endpoint(
                    transaction_ids[0],
                    SimpleNamespace(
                        expense_category=expense_category,
                        transaction_category=transaction_category,
                        transaction_subcategory=subcategory,
                    ),
                    http_request=SimpleNamespace(
                        state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                    ),
                )
            assert classification_not_found.value.status_code == 404

            batch_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None)
                == "/api/transactions/classification/batch"
            )
            batch_result = batch_endpoint(
                SimpleNamespace(
                    transaction_ids=transaction_ids[:2],
                    expense_category=expense_category,
                    transaction_category=transaction_category,
                    transaction_subcategory=subcategory,
                ),
                http_request=owner_request,
            )
            assert batch_result["count"] == 2
            assert [item["id"] for item in batch_result["items"]] == transaction_ids[:2]

            stage_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None)
                == "/api/transactions/{transaction_id}/classification/transaction-category"
            )
            staged = stage_endpoint(
                transaction_ids[3],
                SimpleNamespace(value=transaction_category),
                http_request=owner_request,
            )
            assert staged["transaction_category"] == transaction_category
            assert staged["classification_origin"] == "manual"

            exclude_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None)
                == "/api/transactions/{transaction_id}/exclude"
            )
            excluded = exclude_endpoint(transaction_ids[0], request=owner_request)
            assert excluded["excluded"] is True
            assert excluded["status"] == "excluded"
            restore_endpoint = next(
                route.endpoint
                for route in api.routes
                if getattr(route, "path", None)
                == "/api/transactions/{transaction_id}/restore"
            )
            restored = restore_endpoint(transaction_ids[0], request=owner_request)
            assert restored["excluded"] is False
            assert restored["status"] == "pending"

            def api_endpoint(path: str, method: str):
                return next(
                    route.endpoint
                    for route in api.routes
                    if getattr(route, "path", None) == path
                    and method in (getattr(route, "methods", None) or set())
                )

            manual_result = api_endpoint("/api/transactions/manual", "POST")(
                SimpleNamespace(
                    date=date_in_range,
                    description="Lançamento manual sintético API",
                    amount="31.42",
                    direction="debit",
                    account_id=manual_api_account_id,
                    category=None,
                ),
                http_request=owner_request,
            )
            assert manual_result["amount"] == "-31.42"
            assert manual_result["source"] == "manual"
            manual_transaction = PostgresTransactionListingRepository(
                database, OWNER_A
            ).get(manual_result["id"])
            assert manual_transaction is not None
            assert (
                PostgresTransactionListingRepository(database, OWNER_B).get(
                    manual_result["id"]
                )
                is None
            )

            created_manual_template = api_endpoint(
                "/api/manual-templates", "POST"
            )(
                SimpleNamespace(
                    name="Template sintético API",
                    date=date_in_range,
                    description="Despesa recorrente sintética",
                    direction="debit",
                    account_id=manual_api_account_id,
                    category=None,
                ),
                http_request=owner_request,
            )
            manual_template_id = created_manual_template["id"]
            manual_template_ids.append(manual_template_id)
            templates_for_owner = api_endpoint("/api/manual-templates", "GET")(
                http_request=owner_request
            )["items"]
            assert any(item["id"] == manual_template_id for item in templates_for_owner)
            other_owner_request = SimpleNamespace(
                state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
            )
            assert api_endpoint("/api/manual-templates", "GET")(
                http_request=other_owner_request
            )["items"] == []
            with pytest.raises(HTTPException) as template_not_found:
                api_endpoint("/api/manual-templates/{template_id}", "DELETE")(
                    manual_template_id,
                    http_request=other_owner_request,
                )
            assert template_not_found.value.status_code == 404
            assert api_endpoint("/api/manual-templates/{template_id}", "DELETE")(
                manual_template_id,
                http_request=owner_request,
            ) == {"status": "deleted"}

            sync_request = SimpleNamespace(
                state=SimpleNamespace(
                    principal=AuthenticatedPrincipal(sync_api_owner_id)
                )
            )
            sync_response = asyncio.run(
                api_endpoint("/api/sync", "POST")(http_request=sync_request)
            )
            assert sync_response["source"] == "api"
            assert sync_response["count"] == 1
            synced_rows = PostgresTransactionListingRepository(
                database, sync_api_owner_id
            ).list(date_in_range, date_in_range)
            assert len(synced_rows) == 1
            assert synced_rows[0].source == "pluggy_api"
            assert synced_rows[0].amount == Decimal("-15.25")
            assert (
                PostgresTransactionListingRepository(database, OWNER_B).list(
                    date_in_range, date_in_range
                )
                == []
            )

            rule_payload = SimpleNamespace(
                name="Regra sintética API",
                conditions=[
                    SimpleNamespace(match_type="contains", pattern="__never_match__")
                ],
                expense_category=expense_category,
                transaction_category=transaction_category,
                transaction_subcategory=subcategory,
            )
            created_classification_rule = api_endpoint(
                "/api/classification-rules", "POST"
            )(
                rule_payload,
                http_request=owner_request,
            )
            classification_rule_id = created_classification_rule["rule"]["id"]
            classification_rule_ids.append(classification_rule_id)
            assert created_classification_rule["created"] is True
            assert created_classification_rule["affected"] == 0
            classification_rules_for_owner = api_endpoint(
                "/api/classification-rules", "GET"
            )(request=owner_request)["items"]
            assert any(
                item["id"] == classification_rule_id
                for item in classification_rules_for_owner
            )
            rules_for_other_owner = api_endpoint(
                "/api/classification-rules", "GET"
            )(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                )
            )["items"]
            assert not any(
                item["id"] == classification_rule_id for item in rules_for_other_owner
            )
            with pytest.raises(HTTPException) as rule_not_found:
                api_endpoint("/api/classification-rules/{rule_id}", "DELETE")(
                    classification_rule_id,
                    request=SimpleNamespace(
                        state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                    ),
                )
            assert rule_not_found.value.status_code == 404
            updated_classification_rule = api_endpoint(
                "/api/classification-rules/{rule_id}", "PUT"
            )(
                classification_rule_id,
                SimpleNamespace(
                    name="Regra sintética API atualizada",
                    conditions=rule_payload.conditions,
                    expense_category=expense_category,
                    transaction_category=transaction_category,
                    transaction_subcategory=subcategory,
                ),
                http_request=owner_request,
            )
            assert updated_classification_rule["updated"] is True
            deleted_classification_rule = api_endpoint(
                "/api/classification-rules/{rule_id}", "DELETE"
            )(
                classification_rule_id,
                request=owner_request,
            )
            assert deleted_classification_rule["status"] == "deleted"

            exclusion_payload = SimpleNamespace(
                name="Exclusão sintética API",
                conditions=[
                    {"match_type": "contains", "pattern": "__never_match__"}
                ],
            )
            created_exclusion_rule = api_endpoint("/api/exclusion-rules", "POST")(
                exclusion_payload,
                http_request=owner_request,
            )
            exclusion_rule_id = created_exclusion_rule["rule"]["id"]
            exclusion_rule_ids.append(exclusion_rule_id)
            assert created_exclusion_rule["affected"] == 0
            exclusion_rules_for_owner = api_endpoint(
                "/api/exclusion-rules", "GET"
            )(request=owner_request)["items"]
            assert any(
                item["id"] == exclusion_rule_id for item in exclusion_rules_for_owner
            )
            rules_for_other_owner = api_endpoint("/api/exclusion-rules", "GET")(
                request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                )
            )["items"]
            assert not any(
                item["id"] == exclusion_rule_id for item in rules_for_other_owner
            )
            updated_exclusion_rule = api_endpoint(
                "/api/exclusion-rules/{rule_id}", "PUT"
            )(
                exclusion_rule_id,
                SimpleNamespace(
                    name="Exclusão sintética API atualizada",
                    conditions=exclusion_payload.conditions,
                ),
                http_request=owner_request,
            )
            assert updated_exclusion_rule["rule"]["id"] == exclusion_rule_id
            deleted_exclusion_rule = api_endpoint(
                "/api/exclusion-rules/{rule_id}", "DELETE"
            )(
                exclusion_rule_id,
                request=owner_request,
            )
            assert deleted_exclusion_rule["status"] == "deleted"

            joined = api_endpoint("/api/transactions/join", "POST")(
                SimpleNamespace(
                    transaction_ids=[transaction_ids[0], transaction_ids[3]],
                    description="Composição sintética pela API",
                    category=None,
                    reporting_amount=None,
                    reporting_currency=None,
                ),
                http_request=owner_request,
            )
            joined_transaction = joined["transaction"]
            composition_ids.append(joined_transaction["id"])
            assert joined_transaction["amount"] == "50.50"
            assert joined_transaction["kind"] == "consolidated"
            split_result = api_endpoint(
                "/api/transactions/{transaction_id}/split", "POST"
            )(
                joined_transaction["id"],
                SimpleNamespace(
                    parts=[
                        {"description": "Parte sintética A", "amount": "20.20"},
                        {"description": "Parte sintética B", "amount": "30.30"},
                    ]
                ),
                http_request=owner_request,
            )
            composition_ids.extend(item["id"] for item in split_result["items"][1:])
            assert split_result["items"][0]["status"] == "split"
            assert [item["amount"] for item in split_result["items"][1:]] == [
                "20.20",
                "30.30",
            ]
            with pytest.raises(HTTPException) as composition_not_found:
                api_endpoint("/api/transactions/{transaction_id}/split", "POST")(
                    joined_transaction["id"],
                    SimpleNamespace(
                        parts=[
                            {"description": "Parte A", "amount": "20.20"},
                            {"description": "Parte B", "amount": "30.30"},
                        ]
                    ),
                    http_request=SimpleNamespace(
                        state=SimpleNamespace(principal=AuthenticatedPrincipal(OWNER_B))
                    ),
                )
            assert composition_not_found.value.status_code == 404

        other_owner_repository = PostgresTransactionListingRepository(database, OWNER_B)
        assert other_owner_repository.list(date_in_range, date_in_range) == []
        assert other_owner_repository.list_accounts() == []
        other_owner_listing = finance_service_factory.transaction_listing(
            AuthenticatedPrincipal(OWNER_B)
        ).list_transactions(date_in_range, date_in_range, include_suggestions=False)
        assert other_owner_listing == []
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            fixture_transaction_ids = [*transaction_ids, *composition_ids]
            for rule_id in classification_rule_ids:
                connection.execute(
                    "DELETE FROM finance.classification_rules "
                    "WHERE owner_id = %s AND id = %s",
                    (OWNER_A, rule_id),
                )
            for rule_id in exclusion_rule_ids:
                connection.execute(
                    "DELETE FROM finance.exclusion_rules "
                    "WHERE owner_id = %s AND id = %s",
                    (OWNER_A, rule_id),
                )
            for template_id in manual_template_ids:
                connection.execute(
                    "DELETE FROM finance.manual_templates "
                    "WHERE owner_id = %s AND id = %s",
                    (OWNER_A, template_id),
                )
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (OWNER_A, transaction_ids),
            )
            connection.execute(
                "DELETE FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, fixture_transaction_ids),
            )
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id IN ("
                "SELECT id FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s)",
                (OWNER_A, OWNER_A, csv_api_account_id),
            )
            connection.execute(
                "DELETE FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, csv_api_account_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, csv_api_account_id),
            )
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id IN ("
                "SELECT id FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s)",
                (OWNER_A, OWNER_A, manual_api_account_id),
            )
            connection.execute(
                "DELETE FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, manual_api_account_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, manual_api_account_id),
            )

        with database.owner_transaction(sync_api_owner_id) as connection:
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id IN ("
                "SELECT id FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s)",
                (sync_api_owner_id, sync_api_owner_id, sync_api_account_id),
            )
            connection.execute(
                "DELETE FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s",
                (sync_api_owner_id, sync_api_account_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (sync_api_owner_id, sync_api_account_id),
            )

    with database.owner_transaction(sync_api_owner_id) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s",
                (sync_api_owner_id, sync_api_account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (sync_api_owner_id, sync_api_account_id),
            ).fetchone()[0]
            == 0
        )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (OWNER_A, transaction_ids),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, [*transaction_ids, *composition_ids]),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, csv_api_account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, csv_api_account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, manual_api_account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, manual_api_account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.manual_templates "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, manual_template_ids),
            ).fetchone()[0]
            == 0
        )


def test_postgres_bradesco_reimport_corrects_dates_without_losing_relations_or_decisions():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    repository = PostgresBradescoTransactionImportRepository(database, OWNER_A)
    listing = PostgresTransactionListingRepository(database, OWNER_A)
    writer = PostgresTransactionWriteRepository(database, OWNER_A)
    tags = PostgresTransactionTagRepository(database, OWNER_A)
    account_id = f"fi-bradesco-account-{uuid4().hex}"
    token = uuid4().hex
    first_id = f"fi-bradesco-first-{token}"
    second_id = f"fi-bradesco-second-{token}"
    first_external_id = f"fi-bradesco-row-first-{token}"
    second_external_id = f"fi-bradesco-row-second-{token}"

    def transaction(
        transaction_id: str,
        external_id: str,
        *,
        occurred_on: date,
        purchase_date: str,
        description: str,
        amount: Decimal,
    ) -> Transaction:
        return Transaction(
            id=transaction_id,
            source="bradesco_pdf",
            account_id=account_id,
            occurred_on=occurred_on,
            occurred_at=occurred_on.isoformat(),
            purchase_date=purchase_date,
            installment_number=3,
            total_installments=5,
            description=description,
            amount=amount,
            external_id=external_id,
            kind="expense",
            raw={
                "date": occurred_on.isoformat(),
                "purchase_date": purchase_date,
                "installment_month_offset": 3,
            },
        )

    legacy_rows = [
        transaction(
            first_id,
            first_external_id,
            occurred_on=date(2026, 6, 5),
            purchase_date="2026-06-05",
            description="LOJA SINTÉTICA A (03/05)",
            amount=Decimal("-120.00"),
        ),
        transaction(
            second_id,
            second_external_id,
            occurred_on=date(2026, 6, 8),
            purchase_date="2026-06-08",
            description="LOJA SINTÉTICA B (03/05)",
            amount=Decimal("-40.00"),
        ),
    ]
    fixture_ids = {first_id, second_id}

    try:
        initial = repository.import_bradesco_transactions(legacy_rows)
        assert initial["inserted"] == 2
        assert initial["backup_path"] is None

        source_rows = [listing.get(item.id) for item in legacy_rows]
        assert all(item is not None for item in source_rows)
        first = replace(
            source_rows[0],
            category="Compras gerais",
            expense_category="Despesas adicionais",
            transaction_category="Outros",
            transaction_subcategory="Compras gerais",
            classification_origin="manual",
            exported_at="2026-10-01T00:00:00Z",
            export_hash="sintetico-export-hash",
        )
        writer.upsert(first, preserve_local=False)
        tags.set_tags(first_id, ["decisão preservada"])

        composition = TransactionCompositionService(
            PostgresTransactionCompositionRepository(database, OWNER_A)
        )
        joined, _ = composition.join(
            [first_id, second_id], description="Fatura sintética consolidada"
        )
        fixture_ids.add(joined.id)
        split, parts = composition.split(
            joined.id,
            [
                SplitPart("Parcela A sintética", Decimal("-60.00")),
                SplitPart("Parcela B sintética", Decimal("-100.00")),
            ],
        )
        fixture_ids.update(item.id for item in parts)

        corrected_rows = [
            transaction(
                f"fi-bradesco-refreshed-{token}-1",
                first_external_id,
                occurred_on=date(2026, 9, 5),
                purchase_date="2026-06-05",
                description="LOJA SINTÉTICA A (03/05)",
                amount=Decimal("-120.00"),
            ),
            transaction(
                f"fi-bradesco-refreshed-{token}-2",
                second_external_id,
                occurred_on=date(2026, 9, 8),
                purchase_date="2026-06-08",
                description="LOJA SINTÉTICA B (03/05)",
                amount=Decimal("-40.00"),
            ),
        ]
        corrected = repository.import_bradesco_transactions(corrected_rows)
        assert corrected["inserted"] == 0
        assert corrected["updated"] == 2
        assert corrected["corrected_dates"] == 2
        assert corrected["related_updated"] == 3
        assert corrected["backup_path"] is None

        refreshed_first = listing.get(first_id)
        assert refreshed_first is not None
        assert refreshed_first.occurred_on == date(2026, 9, 5)
        assert refreshed_first.status == "consolidated"
        assert refreshed_first.classification_origin == "manual"
        assert refreshed_first.transaction_subcategory == "Compras gerais"
        assert refreshed_first.export_hash == "sintetico-export-hash"
        assert tags.list_tags(first_id) == ["decisão preservada"]

        refreshed_split = listing.get(split.id)
        assert refreshed_split is not None
        assert refreshed_split.occurred_on == date(2026, 9, 5)
        refreshed_parts = [listing.get(item.id) for item in parts]
        assert all(item is not None for item in refreshed_parts)
        assert {item.occurred_on for item in refreshed_parts if item is not None} == {
            date(2026, 9, 5)
        }

        repeated = repository.import_bradesco_transactions(corrected_rows)
        assert repeated["updated"] == 0
        assert repeated["unchanged"] == 2
        assert repeated["corrected_dates"] == 0
        assert repeated["backup_path"] is None
        assert all(
            item.account_id != account_id
            for item in PostgresTransactionListingRepository(database, OWNER_B).list()
        )
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            fixture_transaction_ids = list(fixture_ids)
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (OWNER_A, fixture_transaction_ids),
            )
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, fixture_transaction_ids),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, list(fixture_ids)),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (OWNER_A, list(fixture_ids)),
            ).fetchone()[0]
            == 0
        )


def test_postgres_sheets_history_import_updates_and_removes_document_snapshot():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    repository = PostgresHistoricalSheetImportRepository(database, OWNER_A)
    document_id = f"fi-sheet-history-{uuid4().hex}"
    sheet_id = f"fi-sheet-{uuid4().hex}"
    first = HistoricalEntry(
        source_document_id=document_id,
        source_sheet_id=sheet_id,
        source_sheet_name="Histórico sintético",
        source_cell="B4",
        period="2026-04",
        date_precision="month",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Mercado",
        component_index=0,
        amount=Decimal("42.50"),
        formula="=20+22.5",
        effective_cell_value=Decimal("42.50"),
    )
    second = replace(
        first,
        source_cell="B5",
        transaction_subcategory="Farmácia",
        amount=Decimal("18.25"),
        formula="=20-1.75",
        effective_cell_value=Decimal("18.25"),
    )

    class _SyntheticHistoryReader:
        result = HistoryParseResult(entries=(first, second), issues=())

        def read_history(self, *, worksheet: str, year: int) -> HistoryParseResult:
            assert worksheet == "Histórico sintético"
            assert year == 2026
            return self.result

    reader = _SyntheticHistoryReader()
    service = GoogleSheetHistoryImportService(repository, reader)

    try:
        first_import = service.import_history(
            worksheet="Histórico sintético", year=2026
        )
        assert first_import.persistence == {"inserted": 2, "updated": 0, "removed": 0}

        revised_first = replace(
            first,
            amount=Decimal("45.00"),
            formula="=20+25",
            effective_cell_value=Decimal("45.00"),
        )
        reader.result = HistoryParseResult(entries=(revised_first,), issues=())
        revised_import = service.import_history(
            worksheet="Histórico sintético", year=2026
        )
        assert revised_import.persistence == {
            "inserted": 0,
            "updated": 1,
            "removed": 1,
        }

        with database.owner_transaction(OWNER_A) as connection:
            rows = connection.execute(
                "SELECT fingerprint, amount, formula, effective_cell_value "
                "FROM finance.historical_entries "
                "WHERE owner_id = %s AND source_document_id = %s",
                (OWNER_A, document_id),
            ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == first.fingerprint
        assert rows[0][1] == Decimal("45.00")
        assert rows[0][2] == "=20+25"
        assert rows[0][3] == "45.00"

        with database.owner_transaction(OWNER_B) as connection:
            assert (
                connection.execute(
                    "SELECT count(*) FROM finance.historical_entries "
                    "WHERE owner_id = %s AND source_document_id = %s",
                    (OWNER_B, document_id),
                ).fetchone()[0]
                == 0
            )
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.historical_entries "
                "WHERE owner_id = %s AND source_document_id = %s",
                (OWNER_A, document_id),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.historical_entries "
                "WHERE owner_id = %s AND source_document_id = %s",
                (OWNER_A, document_id),
            ).fetchone()[0]
            == 0
        )


def test_historical_entries_api_reads_only_authenticated_owner():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    owner_id = uuid4()
    other_owner_id = uuid4()
    document_id = f"fi-history-api-{uuid4().hex}"
    entry = HistoricalEntry(
        source_document_id=document_id,
        source_sheet_id=f"fi-sheet-{uuid4().hex}",
        source_sheet_name="Histórico API sintético",
        source_cell="C8",
        period="2026-05",
        date_precision="month",
        expense_category="Despesas fixas",
        transaction_category="Habitação",
        transaction_subcategory="Energia elétrica",
        component_index=0,
        amount=Decimal("125.70"),
        formula="=125.7",
        effective_cell_value=Decimal("125.70"),
    )
    class SyntheticHistoryReader:
        def read_history(self, *, worksheet: str, year: int) -> HistoryParseResult:
            assert worksheet == "Histórico API sintético"
            assert year == 2026
            return HistoryParseResult(entries=(entry,), issues=())

    factory = PostgresFinanceServiceFactory(database, load_category_catalog())
    with TemporaryDirectory() as app_data_dir:
        settings = Settings(database_path=Path(app_data_dir) / "synthetic.sqlite3")
        with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
            app = create_app(
                auth_verifier=object(),
                finance_service_factory=factory,
                pluggy_connector=object(),
                sheets_client=SyntheticHistoryReader(),
                secret_store=MemorySecretStore(),
            )
        import_endpoint = next(
            route.endpoint
            for route in app.routes
            if getattr(route, "path", None) == "/api/import/google-sheet-history"
        )
        endpoint = next(
            route.endpoint
            for route in app.routes
            if getattr(route, "path", None) == "/api/historical-entries"
        )

        try:
            owner_request = SimpleNamespace(
                state=SimpleNamespace(principal=AuthenticatedPrincipal(owner_id))
            )
            import_result = import_endpoint(
                SimpleNamespace(
                    worksheet="Histórico API sintético",
                    year=2026,
                ),
                http_request=owner_request,
            )
            owner_result = endpoint(
                request=owner_request,
                source_document_id=document_id,
            )
            all_owner_entries = factory.historical_entries_service(
                AuthenticatedPrincipal(owner_id)
            ).list()
            filtered_empty = endpoint(
                request=owner_request,
                source_document_id=f"missing-{document_id}",
            )
            other_result = endpoint(
                request=SimpleNamespace(
                    state=SimpleNamespace(
                        principal=AuthenticatedPrincipal(other_owner_id)
                    )
                ),
                source_document_id=document_id,
            )
            assert owner_result["items"] == [entry.as_dict()]
            assert import_result["status"] == "imported"
            assert import_result["summary"]["inserted"] == 1
            assert len(all_owner_entries) == 1
            assert filtered_empty == {"items": []}
            assert other_result == {"items": []}
        finally:
            with database.owner_transaction(owner_id) as connection:
                connection.execute(
                    "DELETE FROM finance.historical_entries "
                    "WHERE owner_id = %s AND source_document_id = %s",
                    (owner_id, document_id),
                )

    with database.owner_transaction(owner_id) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.historical_entries "
                "WHERE owner_id = %s AND source_document_id = %s",
                (owner_id, document_id),
            ).fetchone()[0]
            == 0
        )


def test_spreadsheet_reconciliation_api_reads_only_authenticated_owner():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    owner_id = uuid4()
    other_owner_id = uuid4()
    transaction_id = f"fi-reconcile-api-{uuid4().hex}"
    transaction = Transaction(
        id=transaction_id,
        source="pluggy_api",
        account_id=f"fi-reconcile-account-{uuid4().hex}",
        occurred_on=date(2026, 5, 12),
        description="Conta de energia sintética",
        amount=Decimal("-125.70"),
        expense_category="Despesas fixas",
        transaction_category="Habitação",
        transaction_subcategory="Energia elétrica",
        classification_origin="manual",
        kind="expense",
    )
    PostgresTransactionWriteRepository(database, owner_id).upsert(transaction)
    entry = HistoricalEntry(
        source_document_id="synthetic-workbook",
        source_sheet_id="sheet-synthetic",
        source_sheet_name="Listas de itens",
        source_cell="E8",
        period="2026-05",
        date_precision="month",
        expense_category="Despesas fixas",
        transaction_category="Habitação",
        transaction_subcategory="Energia elétrica",
        component_index=0,
        amount=Decimal("125.70"),
        formula="=125.7",
        effective_cell_value=Decimal("125.70"),
    )

    def synthetic_parser(
        _path: str,
        *,
        sheet_name: str,
        year: int,
        source_document_id: str | None = None,
    ) -> HistoryParseResult:
        assert sheet_name == "Listas de itens"
        assert year == 2026
        return HistoryParseResult(
            entries=(replace(entry, source_document_id=source_document_id or ""),),
            issues=(),
        )

    class SyntheticWorkbookUpload:
        filename = "conciliacao.xlsx"

        async def read(self) -> bytes:
            return b"synthetic workbook"

    factory = PostgresFinanceServiceFactory(database, load_category_catalog())
    with TemporaryDirectory() as app_data_dir:
        settings = Settings(database_path=Path(app_data_dir) / "synthetic.sqlite3")
        with (
            patch("financial_interpreter.api.app.Settings.from_env", return_value=settings),
            patch("financial_interpreter.api.app.parse_xlsx", synthetic_parser),
        ):
            app = create_app(
                auth_verifier=object(),
                finance_service_factory=factory,
                pluggy_connector=object(),
                secret_store=MemorySecretStore(),
            )
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/reconciliation/spreadsheet"
            )

            try:
                owner_result = asyncio.run(
                    endpoint(
                        http_request=SimpleNamespace(
                            state=SimpleNamespace(
                                principal=AuthenticatedPrincipal(owner_id)
                            )
                        ),
                        file=SyntheticWorkbookUpload(),
                        worksheet="Listas de itens",
                        year=2026,
                    )
                )
                other_result = asyncio.run(
                    endpoint(
                        http_request=SimpleNamespace(
                            state=SimpleNamespace(
                                principal=AuthenticatedPrincipal(other_owner_id)
                            )
                        ),
                        file=SyntheticWorkbookUpload(),
                        worksheet="Listas de itens",
                        year=2026,
                    )
                )
                assert owner_result["summary"]["matched"] == 1
                assert owner_result["summary"]["matched_transactions"] == 1
                assert owner_result["items"][0]["transactions"][0]["id"] == (
                    transaction_id
                )
                assert owner_result["source"] == "pluggy_api"
                assert other_result["summary"]["matched"] == 0
                assert other_result["summary"]["unmatched"] == 1
                assert other_result["items"][0]["transactions"] == []
                with database.owner_transaction(owner_id) as connection:
                    persisted = connection.execute(
                        "SELECT amount, transaction_subcategory FROM finance.transactions "
                        "WHERE owner_id = %s AND id = %s",
                        (owner_id, transaction_id),
                    ).fetchone()
                assert persisted == (Decimal("-125.70"), "Energia elétrica")
            finally:
                with database.owner_transaction(owner_id) as connection:
                    connection.execute(
                        "DELETE FROM finance.transactions "
                        "WHERE owner_id = %s AND id = %s",
                        (owner_id, transaction_id),
                    )

    with database.owner_transaction(owner_id) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = %s",
                (owner_id, transaction_id),
            ).fetchone()[0]
            == 0
        )


def test_bradesco_upload_api_persists_only_to_authenticated_owner():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    owner_id = uuid4()
    other_owner_id = uuid4()
    file_content = b"synthetic Bradesco PDF bytes"

    class SyntheticBradescoParser:
        def parse(
            self,
            path: str | Path,
            *,
            source_name: str | None = None,
            document_id: str | None = None,
            password: str | None = None,
        ) -> list[dict[str, object]]:
            assert Path(path).read_bytes() == file_content
            assert source_name == "fatura-sintetica.pdf"
            assert document_id is not None and document_id.startswith(
                "bradesco-upload:"
            )
            assert password is None
            return [
                {
                    "external_id": document_id,
                    "account_id": "bradesco-card",
                    "date": "2026-06-05",
                    "description": "LOJA SINTÉTICA",
                    "amount": "-125.70",
                    "direction": "debit",
                    "purchase_date": "2026-03-05",
                    "installment_number": 3,
                    "total_installments": 5,
                    "raw": {
                        "purchase_date": "2026-03-05",
                        "installment_month_offset": 3,
                    },
                }
            ]

    class SyntheticPDFUpload:
        filename = "fatura-sintetica.pdf"

        async def read(self) -> bytes:
            return file_content

    factory = PostgresFinanceServiceFactory(database, load_category_catalog())
    parser = SyntheticBradescoParser()
    with TemporaryDirectory() as app_data_dir:
        settings = Settings(database_path=Path(app_data_dir) / "synthetic.sqlite3")
        with (
            patch("financial_interpreter.api.app.Settings.from_env", return_value=settings),
            patch("financial_interpreter.api.app.BradescoPDFParser", return_value=parser),
        ):
            app = create_app(
                auth_verifier=object(),
                finance_service_factory=factory,
                pluggy_connector=object(),
                secret_store=MemorySecretStore(),
            )
        endpoint = next(
            route.endpoint
            for route in app.routes
            if getattr(route, "path", None) == "/api/import/bradesco/files"
        )

        try:
            owner_result = asyncio.run(
                endpoint(
                    request=SimpleNamespace(
                        state=SimpleNamespace(
                            principal=AuthenticatedPrincipal(owner_id)
                        )
                    ),
                    files=[SyntheticPDFUpload()],
                    password=None,
                )
            )
            owner_transactions = PostgresTransactionListingRepository(
                database,
                owner_id,
            ).list()
            other_transactions = PostgresTransactionListingRepository(
                database,
                other_owner_id,
            ).list()
            assert owner_result["status"] == "imported"
            assert owner_result["count"] == 1
            assert owner_result["inserted"] == 1
            assert owner_result["backup_path"] is None
            assert len(owner_transactions) == 1
            assert owner_transactions[0].source == "bradesco_pdf"
            assert owner_transactions[0].amount == Decimal("-125.70")
            assert owner_transactions[0].raw["raw"]["uploaded_filename"] == (
                "fatura-sintetica.pdf"
            )
            assert other_transactions == []
        finally:
            with database.owner_transaction(owner_id) as connection:
                connection.execute(
                    "DELETE FROM finance.transactions "
                    "WHERE owner_id = %s AND source = 'bradesco_pdf'",
                    (owner_id,),
                )
                connection.execute(
                    "DELETE FROM finance.accounts "
                    "WHERE owner_id = %s AND account_id = 'bradesco-card'",
                    (owner_id,),
                )

    with database.owner_transaction(owner_id) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND source = 'bradesco_pdf'",
                (owner_id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = 'bradesco-card'",
                (owner_id,),
            ).fetchone()[0]
            == 0
        )


def test_postgres_sheet_export_api_scopes_to_authenticated_owner():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    owner_id = uuid4()
    other_owner_id = uuid4()
    account_id = f"fi-sheet-preview-account-{uuid4().hex}"
    other_account_id = f"fi-sheet-preview-account-{uuid4().hex}"
    transaction_id = f"fi-sheet-preview-{uuid4().hex}"
    other_transaction_id = f"fi-sheet-preview-{uuid4().hex}"

    class SyntheticSheets:
        previewed: list[Transaction]
        synced: list[Transaction]

        def __init__(self) -> None:
            self.previewed = []
            self.synced = []

        @staticmethod
        def export_hash(transaction: Transaction) -> str:
            return GoogleSheetsClient.export_hash(transaction)

        def preview_transactions(self, transactions) -> dict[str, object]:
            self.previewed = list(transactions)
            ids = [item.id for item in self.previewed if item.exportable]
            return {
                "inserted": len(ids),
                "updated": 0,
                "unchanged": 0,
                "failed": 0,
                "errors": [],
                "would_initialize": bool(ids),
                "changes": {"inserted": ids, "updated": [], "unchanged": []},
            }

        def sync_transactions(self, transactions) -> dict[str, object]:
            self.synced = list(transactions)
            ids = [item.id for item in self.synced if item.exportable]
            return {
                "inserted": len(ids),
                "updated": 0,
                "unchanged": 0,
                "failed": 0,
                "errors": [],
                "would_initialize": bool(ids),
                "changes": {"inserted": ids, "updated": [], "unchanged": []},
            }

    def transaction(item_id: str, item_account: str, description: str) -> Transaction:
        return Transaction(
            id=item_id,
            source="manual",
            account_id=item_account,
            occurred_on=date(2026, 8, 31),
            description=description,
            amount=Decimal("-17.25"),
            category="Despesas variáveis",
            classification_origin="manual",
            expense_category="Despesas variáveis",
            transaction_category="Outros",
            transaction_subcategory="Compras gerais",
            kind="debit",
        )

    writer = PostgresTransactionWriteRepository(database, owner_id)
    other_writer = PostgresTransactionWriteRepository(database, other_owner_id)
    account_store = PostgresAccountPersistenceRepository(database, owner_id)
    other_account_store = PostgresAccountPersistenceRepository(
        database,
        other_owner_id,
    )
    gateway = SyntheticSheets()
    try:
        account_store.save_account(
            {"account_id": account_id, "source": "manual", "alias": None, "raw": {}}
        )
        other_account_store.save_account(
            {
                "account_id": other_account_id,
                "source": "manual",
                "alias": None,
                "raw": {},
            }
        )
        writer.upsert(transaction(transaction_id, account_id, "Owner A sintético"))
        other_writer.upsert(
            transaction(other_transaction_id, other_account_id, "Owner B sintético")
        )

        factory = PostgresFinanceServiceFactory(database, load_category_catalog())
        with TemporaryDirectory() as app_data_dir:
            settings = Settings(database_path=Path(app_data_dir) / "synthetic.sqlite3")
            with patch("financial_interpreter.api.app.Settings.from_env", return_value=settings):
                app = create_app(
                    auth_verifier=object(),
                    finance_service_factory=factory,
                    pluggy_connector=object(),
                    sheets_client=gateway,
                    secret_store=MemorySecretStore(),
                )
            endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/export/preview"
            )
            export_endpoint = next(
                route.endpoint
                for route in app.routes
                if getattr(route, "path", None) == "/api/export"
            )
            result = endpoint(
                request=SimpleNamespace(transaction_ids=[]),
                http_request=SimpleNamespace(
                    state=SimpleNamespace(principal=AuthenticatedPrincipal(owner_id))
                ),
            )

        assert result["status"] == "preview"
        assert result["inserted"] == 1
        assert [item.id for item in gateway.previewed] == [transaction_id]
        persisted_before_export = PostgresTransactionListingRepository(
            database,
            owner_id,
        ).get(transaction_id)
        assert persisted_before_export is not None
        assert persisted_before_export.export_hash is None
        assert persisted_before_export.exported_at is None

        export_result = export_endpoint(
            request=SimpleNamespace(transaction_ids=[]),
            http_request=SimpleNamespace(
                state=SimpleNamespace(principal=AuthenticatedPrincipal(owner_id))
            ),
        )
        assert export_result["status"] == "exported"
        assert export_result["inserted"] == 1
        assert [item.id for item in gateway.synced] == [transaction_id]

        persisted = PostgresTransactionListingRepository(database, owner_id).get(
            transaction_id
        )
        assert persisted is not None
        assert persisted.export_hash == gateway.export_hash(persisted)
        assert persisted.exported_at is not None
        other_persisted = PostgresTransactionListingRepository(
            database,
            other_owner_id,
        ).get(other_transaction_id)
        assert other_persisted is not None
        assert other_persisted.export_hash is None
        assert other_persisted.exported_at is None
    finally:
        with database.owner_transaction(owner_id) as connection:
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = %s",
                (owner_id, transaction_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (owner_id, account_id),
            )
        with database.owner_transaction(other_owner_id) as connection:
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = %s",
                (other_owner_id, other_transaction_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (other_owner_id, other_account_id),
            )


def test_postgres_csv_import_is_idempotent_and_preserves_manual_classification():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    repository = PostgresCSVTransactionImportRepository(database, OWNER_A)
    listing = PostgresTransactionListingRepository(database, OWNER_A)
    writer = PostgresTransactionWriteRepository(database, OWNER_A)
    account_id = f"fi-csv-account-{uuid4().hex}"
    content = (
        "Data;Descrição;Valor;Tipo;Conta\n"
        f"31/08/2026;Mercado sintético;42,50;débito;{account_id}\n"
        f"31/08/2026;Mercado sintético;42,50;débito;{account_id}\n"
    ).encode()
    service = TransactionCSVImportService(
        repository,
        TransactionRuleApplicationService(
            PostgresTransactionRuleRepository(database, OWNER_A)
        ),
    )

    def imported_rows():
        return [
            item
            for item in listing.list(include_replaced=True)
            if item.source == "csv" and item.account_id == account_id
        ]

    try:
        first_import = service.import_files([CSVImportFile("sintetico.csv", content)])
        first_rows = imported_rows()
        assert first_import.count == 2
        assert first_import.issues == []
        assert len(first_rows) == 2
        assert {item.amount for item in first_rows} == {Decimal("-42.50")}
        stable_ids = {item.id for item in first_rows}
        assert any(
            item["account_id"] == account_id for item in repository.list_accounts()
        )

        manually_classified = replace(
            first_rows[0],
            category="Despesas variáveis",
            expense_category="Despesas variáveis",
            transaction_category="Alimentação",
            transaction_subcategory="Mercado",
            classification_origin="manual",
        )
        writer.upsert(manually_classified, preserve_local=False)

        repeated_import = service.import_files(
            [CSVImportFile("sintetico.csv", content)]
        )
        repeated_rows = imported_rows()
        assert repeated_import.count == 2
        assert {item.id for item in repeated_rows} == stable_ids
        assert len(repeated_rows) == 2
        kept_decision = next(
            item for item in repeated_rows if item.id == manually_classified.id
        )
        assert kept_decision.classification_origin == "manual"
        assert kept_decision.transaction_subcategory == "Mercado"
        other_owner = PostgresTransactionListingRepository(database, OWNER_B)
        assert all(item.account_id != account_id for item in other_owner.list())
        assert all(
            item["account_id"] != account_id for item in other_owner.list_accounts()
        )
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id IN ("
                "SELECT id FROM finance.transactions "
                "WHERE owner_id = %s AND source = 'csv' AND account_id = %s)",
                (OWNER_A, OWNER_A, account_id),
            )
            connection.execute(
                "DELETE FROM finance.transactions "
                "WHERE owner_id = %s AND source = 'csv' AND account_id = %s",
                (OWNER_A, account_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND source = 'csv' AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )


def test_transaction_detail_service_loads_postgres_account_tags_and_relations():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    account_id = f"fi-detail-account-{uuid4().hex}"
    parent_id = f"fi-detail-parent-{uuid4().hex}"
    child_id = f"fi-detail-child-{uuid4().hex}"
    repository = PostgresTransactionListingRepository(database, OWNER_A)
    tags = TransactionTagService(PostgresTransactionTagRepository(database, OWNER_A))

    try:
        AccountAliasService(PostgresAccountAliasRepository(database, OWNER_A)).update(
            account_id, "Compras conciliadas"
        )
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                """
                INSERT INTO finance.transactions (
                    owner_id, id, source, account_id, occurred_on, description,
                    amount, currency, source_key, raw_json, kind, status
                ) VALUES (
                    %s, %s, 'derived', %s, DATE '2026-03-01',
                    'Compra consolidada', -80.00, 'BRL', %s,
                    '{"children": []}'::jsonb, 'consolidated', 'pending'
                )
                """,
                (OWNER_A, parent_id, account_id, parent_id),
            )
            connection.execute(
                """
                INSERT INTO finance.transactions (
                    owner_id, id, source, account_id, occurred_on, description,
                    amount, currency, source_key, raw_json, kind, status,
                    excluded, parent_id
                ) VALUES (
                    %s, %s, 'pluggy_api', 'synthetic-card', DATE '2026-03-01',
                    'Compra original', -100.00, 'BRL', %s, '{}'::jsonb,
                    'card', 'consolidated', TRUE, %s
                )
                """,
                (OWNER_A, child_id, child_id, parent_id),
            )
        assert tags.replace(parent_id, ["conferida", " Ajuste ", "CONFERIDA", ""]) == [
            "Ajuste",
            "conferida",
        ]
        with pytest.raises(TransactionTagsValidationError, match="no máximo 20"):
            tags.replace(parent_id, [f"tag-{index}" for index in range(21)])
        with pytest.raises(TransactionTagsNotFound):
            tags.replace("missing-transaction", ["não salva"])
        assert tags.list(parent_id) == ["Ajuste", "conferida"]

        service = TransactionDetailService(repository, {}, tags)
        detail = service.get(parent_id)
        assert detail.transaction.amount == Decimal("-80.00")
        assert detail.account is not None
        assert detail.account["alias"] == "Compras conciliadas"
        assert detail.tags == ["Ajuste", "conferida"]
        assert detail.parent is None
        assert [item.id for item in detail.children] == [child_id]

        child_detail = service.get(child_id)
        assert child_detail.parent is not None
        assert child_detail.parent.id == parent_id

        other_owner_service = TransactionDetailService(
            PostgresTransactionListingRepository(database, OWNER_B),
            {},
            TransactionTagService(PostgresTransactionTagRepository(database, OWNER_B)),
        )
        with pytest.raises(TransactionDetailNotFound):
            other_owner_service.get(parent_id)
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = %s",
                (OWNER_A, parent_id),
            )
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = %s",
                (OWNER_A, child_id),
            )
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = %s",
                (OWNER_A, parent_id),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, [parent_id, child_id]),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = %s",
                (OWNER_A, parent_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )


def test_postgres_transaction_decisions_match_classification_and_lifecycle_services():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    transaction_id = f"fi-decision-{uuid4().hex}"
    repository = PostgresTransactionDecisionRepository(database, OWNER_A)
    catalog = {"Despesas fixas": {"Moradia": ["Energia"]}}
    classification = TransactionClassificationService(repository, catalog)
    lifecycle = TransactionLifecycleService(repository)

    try:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                """
                INSERT INTO finance.transactions (
                    owner_id, id, source, account_id, occurred_on, description,
                    amount, currency, source_key, source_category, raw_json, kind,
                    status, classification_origin, exported_at, export_hash
                ) VALUES (
                    %s, %s, 'pluggy_api', 'synthetic-account', DATE '2026-03-08',
                    'Conta de energia sintética', -123.45, 'BRL', %s, 'utility',
                    '{"provider":"synthetic"}'::jsonb, 'debit', 'pending',
                    'rule', '2026-03-09T10:00:00Z', 'synthetic-export-hash'
                )
                """,
                (OWNER_A, transaction_id, transaction_id),
            )

        original = repository.get(transaction_id)
        assert original is not None
        classified = classification.classify(
            transaction_id,
            "Despesas fixas",
            "Moradia",
            "Energia",
        )
        assert classified.classification_origin == "manual"
        assert classified.source_category == "utility"
        assert classified.amount == Decimal("-123.45")
        assert classified.raw == {"provider": "synthetic"}
        assert classified.exported_at == "2026-03-09T10:00:00Z"
        assert classified.export_hash == "synthetic-export-hash"

        excluded = lifecycle.exclude(transaction_id)
        assert excluded.excluded is True
        assert excluded.status == "excluded"
        attempted_provider_overwrite = replace(
            excluded,
            category="provider-category",
            expense_category="provider-expense",
            transaction_category="provider-transaction",
            transaction_subcategory="provider-subcategory",
            classification_origin="rule",
            excluded=False,
            status="pending",
        )
        repository.upsert(attempted_provider_overwrite)
        protected = repository.get(transaction_id)
        assert protected is not None
        assert protected.category == "Energia"
        assert protected.expense_category == "Despesas fixas"
        assert protected.transaction_category == "Moradia"
        assert protected.transaction_subcategory == "Energia"
        assert protected.classification_origin == "manual"
        assert protected.excluded is True
        assert protected.status == "excluded"

        restored = lifecycle.restore(transaction_id)
        assert restored.excluded is False
        assert restored.status == "pending"
        assert restored.classification_origin == "manual"
        assert restored.expense_category == "Despesas fixas"
        assert restored.export_hash == "synthetic-export-hash"

        other_owner_repository = PostgresTransactionDecisionRepository(
            database, OWNER_B
        )
        assert other_owner_repository.get(transaction_id) is None
        with pytest.raises(KeyError, match=transaction_id):
            other_owner_repository.upsert(restored, preserve_local=False)
        assert repository.get(transaction_id) == restored
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = %s",
                (OWNER_A, transaction_id),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = %s",
                (OWNER_A, transaction_id),
            ).fetchone()[0]
            == 0
        )


def test_postgres_rule_management_reapplies_automatic_decisions():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    transaction_ids = [f"fi-rule-{uuid4().hex}" for _ in range(3)]
    rules = PostgresTransactionRuleRepository(database, OWNER_A)
    decisions = PostgresTransactionDecisionRepository(database, OWNER_A)
    reapplication = TransactionRuleReapplicationService(
        decisions,
        TransactionRuleApplicationService(rules),
    )
    catalog = {"Despesas fixas": {"Moradia": ["Energia"]}}
    classification_management = ClassificationRuleManagementService(
        rules,
        catalog,
        reapplication,
    )
    exclusion_management = ExclusionRuleManagementService(rules, reapplication)
    descriptions = [
        "Conta de luz sintética de teste",
        "Tarifa interna sintética de teste",
        "Compra com decisão manual sintética",
    ]
    with database.owner_transaction(OWNER_A) as connection:
        baseline_classification_rule_ids = {
            row[0]
            for row in connection.execute(
                "SELECT id FROM finance.classification_rules WHERE owner_id = %s",
                (OWNER_A,),
            ).fetchall()
        }
        baseline_exclusion_rule_ids = {
            row[0]
            for row in connection.execute(
                "SELECT id FROM finance.exclusion_rules WHERE owner_id = %s",
                (OWNER_A,),
            ).fetchall()
        }

    try:
        with database.owner_transaction(OWNER_A) as connection:
            connection.cursor().executemany(
                """
                INSERT INTO finance.transactions (
                    owner_id, id, source, account_id, occurred_on, description,
                    amount, currency, source_key, kind, status, category,
                    expense_category, transaction_category, transaction_subcategory,
                    classification_origin
                ) VALUES (
                    %s, %s, 'pluggy_api', 'synthetic-account', DATE '2026-03-09',
                    %s, -15.00, 'BRL', %s, 'debit', 'pending', %s, %s, %s, %s, %s
                )
                """,
                [
                    (
                        OWNER_A,
                        transaction_ids[0],
                        descriptions[0],
                        transaction_ids[0],
                        None,
                        None,
                        None,
                        None,
                        None,
                    ),
                    (
                        OWNER_A,
                        transaction_ids[1],
                        descriptions[1],
                        transaction_ids[1],
                        None,
                        None,
                        None,
                        None,
                        None,
                    ),
                    (
                        OWNER_A,
                        transaction_ids[2],
                        descriptions[2],
                        transaction_ids[2],
                        "Mercado",
                        "Despesas variáveis",
                        "Alimentação",
                        "Mercado",
                        "manual",
                    ),
                ],
            )

        classification_change = classification_management.create(
            name="Conta de luz sintética",
            conditions=(RuleCondition("contains", "Conta de luz sintética"),),
            expense_category="Despesas fixas",
            transaction_category="Moradia",
            transaction_subcategory="Energia",
        )
        assert classification_change.created is True
        assert classification_change.affected == 1
        classified = decisions.get(transaction_ids[0])
        assert classified is not None
        assert classified.classification_origin == "rule"
        assert classified.expense_category == "Despesas fixas"
        assert classified.transaction_subcategory == "Energia"

        exclusion_change = exclusion_management.create(
            name="Ignorar tarifa sintética",
            conditions=(RuleCondition("contains", "Tarifa interna sintética"),),
        )
        assert exclusion_change.affected == 1
        excluded = decisions.get(transaction_ids[1])
        assert excluded is not None
        assert excluded.excluded is True
        assert excluded.status == "excluded"
        assert excluded.classification_origin == "exclusion_rule"
        manually_classified = decisions.get(transaction_ids[2])
        assert manually_classified is not None
        assert manually_classified.category == "Mercado"

        assert exclusion_management.delete(exclusion_change.rule.id) == 1
        restored = decisions.get(transaction_ids[1])
        assert restored is not None
        assert restored.excluded is False
        assert restored.status == "pending"
        assert restored.classification_origin is None

        assert classification_management.delete(classification_change.rule.id) == 1
        unclassified = decisions.get(transaction_ids[0])
        assert unclassified is not None
        assert unclassified.classification_origin is None
        assert unclassified.expense_category is None
        assert unclassified.transaction_subcategory is None

        other_owner_rules = PostgresTransactionRuleRepository(database, OWNER_B)
        assert other_owner_rules.list_rules() == []
        assert other_owner_rules.list_exclusion_rules() == []
        assert other_owner_rules.delete_rule(classification_change.rule.id) is False
        assert (
            other_owner_rules.delete_exclusion_rule(exclusion_change.rule.id) is False
        )
        manual = decisions.get(transaction_ids[2])
        assert manual is not None
        assert manual.classification_origin == "manual"
        assert manual.category == "Mercado"
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            classification_rule_ids = {
                row[0]
                for row in connection.execute(
                    "SELECT id FROM finance.classification_rules WHERE owner_id = %s",
                    (OWNER_A,),
                ).fetchall()
            } - baseline_classification_rule_ids
            exclusion_rule_ids = {
                row[0]
                for row in connection.execute(
                    "SELECT id FROM finance.exclusion_rules WHERE owner_id = %s",
                    (OWNER_A,),
                ).fetchall()
            } - baseline_exclusion_rule_ids
            if classification_rule_ids:
                connection.execute(
                    "DELETE FROM finance.classification_rules "
                    "WHERE owner_id = %s AND id = ANY(%s)",
                    (OWNER_A, list(classification_rule_ids)),
                )
            if exclusion_rule_ids:
                connection.execute(
                    "DELETE FROM finance.exclusion_rules "
                    "WHERE owner_id = %s AND id = ANY(%s)",
                    (OWNER_A, list(exclusion_rule_ids)),
                )
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            ).fetchone()[0]
            == 0
        )
        if classification_rule_ids:
            assert (
                connection.execute(
                    "SELECT count(*) FROM finance.classification_rules "
                    "WHERE owner_id = %s AND id = ANY(%s)",
                    (OWNER_A, list(classification_rule_ids)),
                ).fetchone()[0]
                == 0
            )
        if exclusion_rule_ids:
            assert (
                connection.execute(
                    "SELECT count(*) FROM finance.exclusion_rules "
                    "WHERE owner_id = %s AND id = ANY(%s)",
                    (OWNER_A, list(exclusion_rule_ids)),
                ).fetchone()[0]
                == 0
            )


def test_postgres_manual_transaction_service_preserves_money_and_account_alias():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    account_id = f"fi-manual-account-{uuid4().hex}"
    repository = PostgresManualTransactionRepository(database, OWNER_A)
    listing = PostgresTransactionListingRepository(database, OWNER_A)
    catalog = {"Despesas variáveis": {"Alimentação": ["Supermercado"]}}
    rules = PostgresTransactionRuleRepository(database, OWNER_A)
    service = ManualTransactionService(
        repository,
        TransactionRuleApplicationService(rules),
        lambda value: resolve_manual_category_path(catalog, value),
    )
    category = '["Despesas variáveis", "Alimentação", "Supermercado"]'
    source_key: str | None = None

    try:
        created = service.create(
            occurred_on=date(2026, 3, 10),
            description=" Compra no mercado sintético ",
            amount="42,50",
            direction=" DEBIT ",
            account_id=account_id,
            category=category,
        )
        source_key = created.source_key
        assert created.amount == Decimal("-42.50")
        assert created.description == "Compra no mercado sintético"
        assert created.classification_origin == "manual"
        assert created.transaction_subcategory == "Supermercado"

        stored = listing.get(created.id)
        assert stored == created
        account = next(
            item
            for item in repository.list_accounts()
            if item["account_id"] == account_id
        )
        assert account["source"] == "manual"
        assert account["api_name"] == account_id
        assert account["currency"] == "BRL"
        assert account["alias"] is None

        aliases = PostgresAccountAliasRepository(database, OWNER_A)
        aliases.set_account_alias(account_id, "Conta sintética")
        repository.save_account(
            {
                "account_id": account_id,
                "source": "manual",
                "api_name": "Conta atualizada",
                "currency": "USD",
            }
        )
        refreshed_account = next(
            item
            for item in repository.list_accounts()
            if item["account_id"] == account_id
        )
        assert refreshed_account["alias"] == "Conta sintética"
        assert refreshed_account["api_name"] == "Conta atualizada"

        service.create(
            occurred_on=date(2026, 3, 10),
            description="Compra no mercado sintético",
            amount="42,50",
            direction="debit",
            account_id=account_id,
            category=None,
        )
        stored_after_duplicate = listing.get(created.id)
        assert stored_after_duplicate is not None
        assert stored_after_duplicate.classification_origin == "manual"
        assert stored_after_duplicate.transaction_subcategory == "Supermercado"
        assert (
            len(
                [
                    item
                    for item in listing.list(
                        include_replaced=True,
                        include_source_deleted=True,
                    )
                    if item.source_key == created.source_key
                ]
            )
            == 1
        )

        other_owner_repository = PostgresManualTransactionRepository(database, OWNER_B)
        assert other_owner_repository.list_accounts() == []
        assert (
            PostgresTransactionListingRepository(database, OWNER_B).get(created.id)
            is None
        )
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            if source_key is not None:
                connection.execute(
                    "DELETE FROM finance.transactions WHERE owner_id = %s AND source_key = %s",
                    (OWNER_A, source_key),
                )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )
        if source_key is not None:
            assert (
                connection.execute(
                    "SELECT count(*) FROM finance.transactions "
                    "WHERE owner_id = %s AND source_key = %s",
                    (OWNER_A, source_key),
                ).fetchone()[0]
                == 0
            )


def test_postgres_manual_template_service_supports_update_and_owner_scope():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    repository = PostgresManualTemplateRepository(database, OWNER_A)
    service = ManualTemplateManagementService(repository)
    template_id: str | None = None

    try:
        template = service.create(
            name="  Conta de telefone sintética ",
            occurred_on=date(2026, 3, 11),
            description="  Plano móvel mensal ",
            direction=" CREDIT ",
            account_id=" conta-sintetica ",
            category=" Telecomunicações ",
        )
        template_id = template.id
        assert template.name == "Conta de telefone sintética"
        assert template.description == "Plano móvel mensal"
        assert template.direction == "credit"
        assert template.account_id == "conta-sintetica"
        assert template.category == "Telecomunicações"
        assert service.list() == [template]

        disabled = replace(template, name="Versão inativa", enabled=False)
        repository.save_manual_template(disabled)
        assert service.list() == []

        updated = replace(disabled, name="Versão atualizada", enabled=True)
        repository.save_manual_template(updated)
        assert service.list() == [updated]

        other_owner_repository = PostgresManualTemplateRepository(database, OWNER_B)
        assert other_owner_repository.list_manual_templates() == []
        assert other_owner_repository.delete_manual_template(template.id) is False
        assert service.delete(template.id) is True
        assert service.delete(template.id) is False
        assert service.list() == []
    finally:
        if template_id is not None:
            with database.owner_transaction(OWNER_A) as connection:
                connection.execute(
                    "DELETE FROM finance.manual_templates "
                    "WHERE owner_id = %s AND id = %s",
                    (OWNER_A, template_id),
                )

    if template_id is not None:
        with database.owner_transaction(OWNER_A) as connection:
            assert (
                connection.execute(
                    "SELECT count(*) FROM finance.manual_templates "
                    "WHERE owner_id = %s AND id = %s",
                    (OWNER_A, template_id),
                ).fetchone()[0]
                == 0
            )


def test_postgres_analysis_service_reads_transactions_and_investment_snapshots():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    transaction_ids = [f"fi-analysis-{uuid4().hex}" for _ in range(2)]
    investment_ids = [
        f"fi-analysis-investment-{uuid4().hex}",
        f"pluggy-account:fi-analysis-{uuid4().hex}",
    ]
    service = TransactionAnalysisService(
        PostgresTransactionAnalysisRepository(database, OWNER_A)
    )

    try:
        with database.owner_transaction(OWNER_A) as connection:
            connection.cursor().executemany(
                """
                INSERT INTO finance.transactions (
                    owner_id, id, source, account_id, occurred_on, description,
                    amount, currency, source_key, kind, status, classification_origin,
                    expense_category, transaction_category, transaction_subcategory
                ) VALUES (
                    %s, %s, 'manual', 'synthetic-analysis-account', DATE '2026-03-10',
                    %s, %s, 'BRL', %s, %s, 'pending', 'manual', %s, %s, %s
                )
                """,
                [
                    (
                        OWNER_A,
                        transaction_ids[0],
                        "Aluguel sintético",
                        -40.00,
                        transaction_ids[0],
                        "debit",
                        "Despesas fixas",
                        "Moradia",
                        "Aluguel",
                    ),
                    (
                        OWNER_A,
                        transaction_ids[1],
                        "Salário sintético",
                        100.00,
                        transaction_ids[1],
                        "credit",
                        "Receitas",
                        "Salário",
                        "Salário",
                    ),
                ],
            )
            connection.cursor().executemany(
                """
                INSERT INTO finance.investment_snapshots (
                    owner_id, investment_id, captured_on, item_id, name, type,
                    subtype, institution, balance, currency, amount_profit,
                    amount_withdrawal, due_date, investment_status, raw_json
                ) VALUES (
                    %s, %s, %s, 'synthetic-item', %s, %s, %s, 'Banco sintético',
                    %s, 'BRL', %s, %s, %s, 'ACTIVE', %s::jsonb
                )
                """,
                [
                    (
                        OWNER_A,
                        investment_ids[0],
                        date(2026, 3, 10),
                        "CDB sintético",
                        "FIXED_INCOME",
                        "CDB",
                        100.00,
                        5.00,
                        2.00,
                        "2026-04-01",
                        '{"synthetic":true}',
                    ),
                    (
                        OWNER_A,
                        investment_ids[0],
                        date(2026, 3, 11),
                        "CDB sintético",
                        "FIXED_INCOME",
                        "CDB",
                        125.00,
                        5.00,
                        2.00,
                        "2026-04-01",
                        '{"synthetic":true}',
                    ),
                    (
                        OWNER_A,
                        investment_ids[1],
                        date(2026, 3, 11),
                        "Saldo automático sintético",
                        "ACCOUNT_BALANCE",
                        "SAVINGS",
                        80.00,
                        0.00,
                        0.00,
                        None,
                        (
                            '{"snapshot_kind":"account_reported_balance",'
                            '"reported_kind":"savings","account_name":"Poupança"}'
                        ),
                    ),
                ],
            )

        result = service.analyze(
            start=date(2026, 3, 10),
            end=date(2026, 3, 11),
            compare_start=date(2026, 3, 10),
            compare_end=date(2026, 3, 10),
        )
        current = result["current"]
        assert current["summary"]["transaction_count"] == 2
        assert current["summary"]["expense_total"] == "40.00"
        assert current["summary"]["income_total"] == "100.00"
        assert current["investments"]["portfolio"]["balance"] == "125.00"
        assert current["investments"]["portfolio"]["profit"] == "5.00"
        assert current["investments"]["portfolio"]["withdrawal_available"] == "2.00"
        assert current["investments"]["portfolio"]["snapshot_date"] == "2026-03-11"
        assert current["investments"]["portfolio_change"] == "25.00"
        reported_balances = current["investments"]["account_reported_balances"]
        assert reported_balances["balance"] == "80.00"
        assert reported_balances["positions"][0]["reported_kind"] == "savings"

        other_owner_result = TransactionAnalysisService(
            PostgresTransactionAnalysisRepository(database, OWNER_B)
        ).analyze(start=date(2026, 3, 10), end=date(2026, 3, 11))
        assert other_owner_result["current"]["summary"]["transaction_count"] == 0
        assert (
            other_owner_result["current"]["investments"]["portfolio"]["available"]
            is False
        )
        assert (
            other_owner_result["current"]["investments"]["account_reported_balances"][
                "available"
            ]
            is False
        )
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.investment_snapshots "
                "WHERE owner_id = %s AND investment_id = ANY(%s)",
                (OWNER_A, investment_ids),
            )
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.investment_snapshots "
                "WHERE owner_id = %s AND investment_id = ANY(%s)",
                (OWNER_A, investment_ids),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            ).fetchone()[0]
            == 0
        )


def test_postgres_transaction_composition_joins_and_splits_atomically():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    source_ids = [f"fi-compose-{uuid4().hex}" for _ in range(2)]
    fixture_ids = list(source_ids)
    writer = PostgresTransactionWriteRepository(database, OWNER_A)
    repository = PostgresTransactionCompositionRepository(database, OWNER_A)
    service = TransactionCompositionService(repository)

    try:
        for transaction_id, amount, description in zip(
            source_ids,
            (Decimal("-30.00"), Decimal("-20.00")),
            ("Compra sintética A", "Compra sintética B"),
            strict=True,
        ):
            writer.upsert(
                Transaction(
                    id=transaction_id,
                    source="manual",
                    account_id="synthetic-composition-account",
                    occurred_on=date(2026, 3, 12),
                    description=description,
                    amount=amount,
                    external_id=transaction_id,
                    kind="debit",
                )
            )

        consolidated, joined_children = service.join(
            source_ids, description="Compra consolidada sintética"
        )
        fixture_ids.append(consolidated.id)
        assert consolidated.amount == Decimal("-50.00")
        assert consolidated.kind == "consolidated"
        assert {child.id for child in joined_children} == set(source_ids)
        for child in joined_children:
            stored_child = repository.get(child.id)
            assert stored_child is not None
            assert stored_child.status == "consolidated"
            assert stored_child.excluded is True
            assert stored_child.parent_id == consolidated.id

        updated_parent, split_children = service.split(
            consolidated.id,
            [
                SplitPart("Parcela sintética A", Decimal("-30.00")),
                SplitPart("Parcela sintética B", Decimal("-20.00")),
            ],
        )
        fixture_ids.extend(child.id for child in split_children)
        assert updated_parent.status == "split"
        assert updated_parent.excluded is True
        assert len(split_children) == 2
        assert sum((child.amount for child in split_children), Decimal(0)) == Decimal(
            "-50.00"
        )
        for child in split_children:
            stored_child = repository.get(child.id)
            assert stored_child is not None
            assert stored_child.parent_id == consolidated.id
            assert stored_child.amount == child.amount

        other_owner_repository = PostgresTransactionCompositionRepository(
            database, OWNER_B
        )
        assert other_owner_repository.get(consolidated.id) is None
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, fixture_ids),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, fixture_ids),
            ).fetchone()[0]
            == 0
        )


def test_postgres_transaction_sync_preserves_decisions_fallback_and_snapshots(
    monkeypatch,
):
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    from financial_interpreter.infrastructure.postgres import (
        transaction_sync as sync_module,
    )

    database = PostgresDatabase(connection_string)
    repository = PostgresTransactionSyncRepository(database, OWNER_A)
    listing = PostgresTransactionListingRepository(database, OWNER_A)
    writer = PostgresTransactionWriteRepository(database, OWNER_A)
    tag_repository = PostgresTransactionTagRepository(database, OWNER_A)
    analysis = PostgresTransactionAnalysisRepository(database, OWNER_A)
    account_id = f"fi-sync-account-{uuid4().hex}"
    source_token = f"fi-sync-source-{uuid4().hex}"
    official_id = f"fi-sync-stable-{uuid4().hex}"
    matched_fallback_id = f"fi-sync-matched-fallback-{uuid4().hex}"
    obsolete_fallback_id = f"fi-sync-obsolete-fallback-{uuid4().hex}"
    investment_id = f"fi-sync-investment-{uuid4().hex}"
    account_investment_id = f"pluggy-account:fi-sync-item-{uuid4().hex}:pocket"
    item_id = f"fi-sync-item-{uuid4().hex}"
    transaction_ids = [official_id, matched_fallback_id, obsolete_fallback_id]
    investment_ids = [investment_id, account_investment_id]

    class _FrozenClock:
        current = DateTime(2026, 3, 10, 12, tzinfo=UTC)

        @classmethod
        def now(cls):
            return cls.current

    monkeypatch.setattr(sync_module, "datetime", _FrozenClock)
    official = Transaction(
        id=official_id,
        source="pluggy_api",
        account_id=account_id,
        occurred_on=date(2026, 3, 10),
        description="Mercado Central sintético",
        amount=Decimal("-42.50"),
        external_id=f"pluggy-api:{source_token}",
        category="Alimentação",
        expense_category="Despesas variáveis",
        transaction_category="Alimentação",
        transaction_subcategory="Supermercado",
        classification_origin="manual",
        kind="debit",
    )
    matched_fallback = replace(
        official,
        id=matched_fallback_id,
        source="meu_pluggy",
        account_id="synthetic-browser-account",
        occurred_on=date(2026, 3, 9),
        external_id=f"meu-pluggy:{source_token}",
    )
    obsolete_fallback = replace(
        matched_fallback,
        id=obsolete_fallback_id,
        occurred_on=date(2026, 3, 5),
        description="Compra legada sintética",
        amount=Decimal("-9.90"),
        external_id=f"meu-pluggy:{source_token}-obsolete",
    )
    raw_record = {
        "id": f"fi-provider-refresh-{uuid4().hex}",
        "external_id": f"pluggy-api:{source_token}",
        "date": "2026-03-10",
        "description": "Mercado Central sintético",
        "amount": "42.50",
        "direction": "debit",
        "kind": "debit",
        "account_id": account_id,
    }
    result = SimpleNamespace(
        status="synchronized",
        records=[raw_record],
        message="Sincronização sintética concluída",
        accounts=[
            {
                "account_id": account_id,
                "source": "pluggy_api",
                "item_id": item_id,
                "institution": "Banco sintético",
                "api_name": "Conta corrente sintética",
                "currency": "BRL",
            }
        ],
        investments=[
            {
                "investment_id": investment_id,
                "item_id": item_id,
                "name": "CDB sintético",
                "type": "FIXED_INCOME",
                "subtype": "CDB",
                "institution": "Banco sintético",
                "balance": "125.00",
                "currency": "BRL",
                "amount_profit": "5.00",
                "amount_withdrawal": "2.00",
                "investment_status": "ACTIVE",
                "raw": {"synthetic": True},
            }
        ],
        account_investments=[
            {
                "investment_id": account_investment_id,
                "item_id": item_id,
                "name": "Poupança sintética",
                "type": "ACCOUNT_BALANCE",
                "subtype": "SAVINGS",
                "balance": "80.00",
                "currency": "BRL",
                "investment_status": "ACTIVE",
                "raw": {"snapshot_kind": "account_reported_balance"},
            }
        ],
        account_item_ids=[item_id],
    )

    class _SyntheticConnector:
        async def sync(self):
            return result

    rules = PostgresTransactionRuleRepository(database, OWNER_A)
    service = TransactionSyncService(
        repository, TransactionRuleApplicationService(rules)
    )
    aliases = PostgresAccountAliasRepository(database, OWNER_A)

    try:
        writer.upsert(official)
        writer.upsert(matched_fallback)
        writer.upsert(obsolete_fallback)
        aliases.set_account_alias(account_id, "Conta sintética")
        tag_repository.set_tags(obsolete_fallback_id, ["fixture"])

        repository.upsert_many_fallback(
            [matched_fallback], primary_sources=("pluggy_api",)
        )
        assert listing.get(matched_fallback_id) is not None
        with database.owner_transaction(OWNER_A) as connection:
            assert (
                connection.execute(
                    "SELECT count(*) FROM finance.transactions "
                    "WHERE owner_id = %s AND source_key = %s",
                    (OWNER_A, matched_fallback.source_key),
                ).fetchone()[0]
                == 1
            )

        summary = asyncio.run(service.sync(_SyntheticConnector(), mode="api"))
        assert summary.status == "synchronized"
        assert summary.count == 1
        assert summary.source == "api"

        stored = listing.get(official_id)
        assert stored is not None
        assert stored.amount == Decimal("-42.50")
        assert stored.category == "Alimentação"
        assert stored.transaction_subcategory == "Supermercado"
        assert stored.classification_origin == "manual"
        assert listing.get(matched_fallback_id) is None
        assert listing.get(obsolete_fallback_id) is None
        assert tag_repository.list_tags(obsolete_fallback_id) == []

        account = next(
            item
            for item in repository.list_accounts()
            if item["account_id"] == account_id
        )
        assert account["alias"] == "Conta sintética"
        assert account["api_name"] == "Conta corrente sintética"

        snapshots = analysis.list_investment_snapshots()
        assert {item["investment_id"] for item in snapshots} == set(investment_ids)
        portfolio_snapshot = next(
            item for item in snapshots if item["investment_id"] == investment_id
        )
        assert portfolio_snapshot["balance"] == Decimal("125.00")
        assert portfolio_snapshot["amount_profit"] == Decimal("5.00")

        presence = TransactionSourcePresenceService(repository)
        assert (
            presence.apply_pluggy_deletion_event(
                [source_token],
                currently_present_ids=[],
                event_id="event-synthetic-delete",
            )
            == 1
        )
        deleted = listing.get(official_id)
        assert deleted is not None
        assert deleted.source_deleted_at is not None
        assert deleted.source_deletion_event_id == "event-synthetic-delete"
        assert deleted.status == "pending"
        assert deleted.classification_origin == "manual"
        assert listing.list() == []
        assert listing.list(include_source_deleted=True) == [deleted]

        restored_summary = asyncio.run(service.sync(_SyntheticConnector(), mode="api"))
        assert restored_summary.count == 1
        restored = listing.get(official_id)
        assert restored is not None
        assert restored.source_deleted_at is None
        assert restored.source_deletion_event_id is None
        assert restored.classification_origin == "manual"

        _FrozenClock.current = DateTime(2026, 3, 11, 12, tzinfo=UTC)
        repository.save_investment_snapshots(
            [], account_investments=[], account_item_ids=[item_id]
        )
        latest_account_snapshot = next(
            item
            for item in analysis.list_investment_snapshots()
            if item["investment_id"] == account_investment_id
            and item["captured_on"] == date(2026, 3, 11)
        )
        assert latest_account_snapshot["balance"] == Decimal("0.00")
        assert latest_account_snapshot["investment_status"] == "CLOSED"
        assert latest_account_snapshot["raw_json"]["closed_by_account_refresh"] is True

        assert (
            PostgresTransactionSyncRepository(database, OWNER_B).list_accounts() == []
        )
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (OWNER_A, transaction_ids),
            )
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            )
            connection.execute(
                "DELETE FROM finance.investment_snapshots "
                "WHERE owner_id = %s AND investment_id = ANY(%s)",
                (OWNER_A, investment_ids),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.investment_snapshots "
                "WHERE owner_id = %s AND investment_id = ANY(%s)",
                (OWNER_A, investment_ids),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (OWNER_A, transaction_ids),
            ).fetchone()[0]
            == 0
        )


def test_postgres_sheet_export_service_persists_only_successful_sync_state():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    repository = PostgresTransactionSheetExportRepository(database, OWNER_A)
    writer = PostgresTransactionWriteRepository(database, OWNER_A)
    account_persistence = PostgresAccountPersistenceRepository(database, OWNER_A)
    account_repository = PostgresTransactionListingRepository(database, OWNER_A)
    account_id = f"fi-sheets-account-{uuid4().hex}"
    parent_id = f"fi-sheets-parent-{uuid4().hex}"
    child_id = f"fi-sheets-child-{uuid4().hex}"
    transaction_ids = [parent_id, child_id]

    class _SyntheticSheets:
        def __init__(self):
            self.remote_hashes: dict[str, str] = {}
            self.previewed: list[Transaction] = []

        @staticmethod
        def export_hash(transaction: Transaction) -> str:
            return GoogleSheetsClient.export_hash(transaction)

        def _result(self, transactions, *, persist: bool) -> dict:
            changes = {"inserted": [], "updated": [], "unchanged": []}
            hashes = {}
            for transaction in transactions:
                export_hash = self.export_hash(transaction)
                hashes[transaction.id] = export_hash
                previous_hash = self.remote_hashes.get(transaction.id)
                if previous_hash is None:
                    changes["inserted"].append(transaction.id)
                elif previous_hash == export_hash:
                    changes["unchanged"].append(transaction.id)
                else:
                    changes["updated"].append(transaction.id)
            if persist:
                self.remote_hashes.update(hashes)
            return {
                "inserted": len(changes["inserted"]),
                "updated": len(changes["updated"]),
                "unchanged": len(changes["unchanged"]),
                "changes": changes,
            }

        def preview_transactions(self, transactions) -> dict:
            self.previewed = list(transactions)
            return self._result(self.previewed, persist=False)

        def sync_transactions(self, transactions) -> dict:
            return self._result(list(transactions), persist=True)

    parent = Transaction(
        id=parent_id,
        source="manual",
        account_id=account_id,
        occurred_on=date(2026, 4, 1),
        description="Composição sintética",
        amount=Decimal("-100.00"),
        category="Despesas variáveis",
        classification_origin="manual",
        kind="debit",
        raw={"children": [child_id]},
    )
    child = Transaction(
        id=child_id,
        source="manual",
        account_id=account_id,
        occurred_on=date(2026, 4, 1),
        description="Parcela sintética",
        amount=Decimal("-40.00"),
        category="Despesas variáveis",
        classification_origin="manual",
        kind="debit",
        parent_id=parent_id,
    )
    gateway = _SyntheticSheets()

    try:
        account_persistence.save_account(
            {
                "account_id": account_id,
                "source": "manual",
                "alias": "Cartão sintético",
                "raw": {},
            }
        )
        writer.upsert_many((parent, child))

        service = TransactionSheetExportService(repository, gateway)
        preview = service.preview([child_id])
        assert preview["inserted"] == 2
        assert {item.id for item in gateway.previewed} == set(transaction_ids)
        assert all(
            item.raw.get("_account_alias") == "Cartão sintético"
            for item in gateway.previewed
        )
        before_export = account_repository.get(child_id)
        assert before_export is not None
        assert before_export.export_hash is None
        assert before_export.exported_at is None

        exported = service.export([child_id])
        assert exported["inserted"] == 2
        saved_parent = next(
            item
            for item in repository.list(include_replaced=True)
            if item.id == parent_id
        )
        saved_child = next(
            item
            for item in repository.list(include_replaced=True)
            if item.id == child_id
        )
        assert saved_parent.export_hash == gateway.remote_hashes[parent_id]
        assert saved_child.export_hash == gateway.remote_hashes[child_id]
        assert saved_parent.exported_at is not None
        assert saved_child.exported_at is not None
        assert saved_child.raw["_account_alias"] == "Cartão sintético"

        unchanged = service.preview([child_id])
        assert unchanged["unchanged"] == 2
        assert unchanged["inserted"] == 0

        writer.upsert(
            replace(saved_child, excluded=True, status="excluded"),
            preserve_local=False,
        )
        updated = service.export([child_id])
        assert updated["updated"] == 1
        assert updated["changes"]["updated"] == [child_id]
        refreshed_child = next(
            item
            for item in repository.list(include_replaced=True)
            if item.id == child_id
        )
        assert refreshed_child.status == "excluded"
        assert refreshed_child.export_hash == gateway.remote_hashes[child_id]
        assert PostgresTransactionListingRepository(database, OWNER_B).list() == []
    finally:
        with database.owner_transaction(OWNER_A) as connection:
            connection.execute(
                "DELETE FROM finance.transaction_tags "
                "WHERE owner_id = %s AND transaction_id = ANY(%s)",
                (OWNER_A, transaction_ids),
            )
            connection.execute(
                "DELETE FROM finance.transactions WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            )
            connection.execute(
                "DELETE FROM finance.accounts WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            )

    with database.owner_transaction(OWNER_A) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.transactions "
                "WHERE owner_id = %s AND id = ANY(%s)",
                (OWNER_A, transaction_ids),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM finance.accounts "
                "WHERE owner_id = %s AND account_id = %s",
                (OWNER_A, account_id),
            ).fetchone()[0]
            == 0
        )


def test_postgres_settings_management_scopes_values_and_secret_markers():
    if os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_INTEGRATION_TESTS=1 to opt into PostgreSQL writes"
        )

    connection_string = _configured_dsn("FINANCE_POSTGRES_TEST_DSN")
    if not connection_string:
        pytest.skip("FINANCE_POSTGRES_TEST_DSN is not configured")

    database = PostgresDatabase(connection_string)
    owner_a, owner_b = uuid4(), uuid4()
    principal_a, principal_b = (
        AuthenticatedPrincipal(owner_a),
        AuthenticatedPrincipal(owner_b),
    )
    factory = PostgresFinanceServiceFactory(database, load_category_catalog())
    repository = factory.settings_management_repository(principal_a)
    other_repository = factory.settings_management_repository(principal_b)
    secrets = MemorySecretStore()
    service = SettingsManagementService(repository, secrets, Settings())

    try:
        effective = service.update(
            {"google_worksheet": "  Aba sintética  ", "historical_year": "2025"},
            {"pluggy_client_secret": "synthetic-settings-secret"},
        )

        assert effective.google_worksheet == "Aba sintética"
        assert effective.historical_year == 2025
        stored = repository.list_settings()
        assert stored["google_worksheet"]["value"] == "Aba sintética"
        assert stored["historical_year"]["value"] == "2025"
        assert stored["pluggy_client_secret"]["value"] is None
        assert stored["pluggy_client_secret"]["is_secret"] is True
        assert secrets.get("pluggy-client-secret") == "synthetic-settings-secret"
        assert other_repository.list_settings() == {}
        assert "synthetic-settings-secret" not in repr(stored)

        with database.owner_transaction(owner_a) as connection:
            rows = connection.execute(
                """
                SELECT value, is_secret FROM finance.app_settings
                WHERE owner_id = %s AND key = 'pluggy_client_secret'
                """,
                (owner_a,),
            ).fetchall()
        assert rows == [(None, True)]

        service.update({}, {"pluggy_client_secret": "  "})
        assert secrets.get("pluggy-client-secret") is None
        assert "pluggy_client_secret" not in repository.list_settings()
    finally:
        with database.owner_transaction(owner_a) as connection:
            connection.execute(
                "DELETE FROM finance.app_settings WHERE owner_id = %s",
                (owner_a,),
            )
        with database.owner_transaction(owner_b) as connection:
            connection.execute(
                "DELETE FROM finance.app_settings WHERE owner_id = %s",
                (owner_b,),
            )

    assert repository.list_settings() == {}
    assert other_repository.list_settings() == {}
