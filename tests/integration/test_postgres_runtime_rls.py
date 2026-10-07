from __future__ import annotations

import os
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotenv import dotenv_values

from financial_interpreter.infrastructure.postgres.account_alias import (
    PostgresAccountAliasRepository,
)
from financial_interpreter.infrastructure.postgres.session import PostgresDatabase
from financial_interpreter.modules.finance.account_alias import AccountAliasService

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
