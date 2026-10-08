import importlib.util
import io
import json
from pathlib import Path

import pytest

from financial_interpreter.infrastructure.postgres.migrations import (
    PostgresMigrationError,
    load_migrations,
)

spec = importlib.util.spec_from_file_location(
    "check_supabase", Path(__file__).resolve().parents[1] / "scripts/check_supabase.py"
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def history():
    return [
        {"version": m.version, "name": m.name, "sha256": m.sha256}
        for m in load_migrations("finance")
    ]


def test_history_distinguishes_current_pending_and_drift():
    rows = history()
    assert check.check_history("finance", rows) == ()
    assert check.check_history("finance", rows[:1]) == (2, 3)
    rows[0]["sha256"] = "modified"
    with pytest.raises((ValueError, PostgresMigrationError)):
        check.check_history("finance", rows)


@pytest.mark.parametrize(
    "rows", [history()[1:], history() + history()[:1], [{"version": 999, "name": "future", "sha256": "unknown"}]]
)
def test_rejects_gaps_duplicate_and_unknown_versions(rows):
    with pytest.raises((ValueError, PostgresMigrationError)):
        check.check_history("finance", rows)


def test_api_uses_readonly_fixed_query_and_no_token_in_url():
    class Opener:
        def open(self, request, *, timeout):
            payload = json.loads(request.data)
            assert payload["read_only"] is True
            assert payload["query"].startswith(
                "SELECT version,name,sha256 FROM finance.schema_migrations"
            )
            assert request.get_header("Authorization") == "Bearer synthetic-secret"
            assert "synthetic-secret" not in request.full_url
            assert timeout == 20
            return io.BytesIO(json.dumps(history()).encode())

    assert (
        check.inspect_project("finance", "a" * 20, "synthetic-secret", opener=Opener())
        == ()
    )


def test_accepts_original_sql_filename_history_without_ignoring_checksum():
    rows = history()
    for row in rows:
        row["name"] += ".sql"
    assert check.check_history("finance", rows) == ()
    rows[0]["sha256"] = "changed"
    with pytest.raises(PostgresMigrationError):
        check.check_history("finance", rows)
