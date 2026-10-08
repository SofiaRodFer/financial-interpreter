import subprocess
import sys
from pathlib import Path

import pytest
from dotenv import dotenv_values

from financial_interpreter.infrastructure.local_env import (
    LocalEnvError,
    local_secret_status,
    upsert_local_secret,
)


@pytest.fixture
def env_file(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(".env\n.env.*\n!.env.example\n")
    return tmp_path / ".env"


def test_secret_update_preserves_other_settings_and_round_trips_quotes(env_file):
    env_file.write_text("# keep comment\nUNRELATED=value\nTOKEN=old\n")
    value = "synthetic'password#with$()and`backticks`"
    upsert_local_secret(env_file, "TOKEN", value)
    values = dotenv_values(env_file)
    assert values == {"UNRELATED": "value", "TOKEN": value}
    assert "# keep comment" in env_file.read_text()
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert local_secret_status(env_file, ["TOKEN", "ABSENT"]) == {
        "TOKEN": True,
        "ABSENT": False,
    }
    assert sorted(p.name for p in env_file.parent.glob(".env*")) == [
        ".env",
        ".env.lock",
    ]


@pytest.mark.parametrize(
    "name,value",
    [
        ("VITE_TOKEN", "secret"),
        ("TOKEN", "${EXPAND_ME}"),
        ("TOKEN", "one\ntwo"),
        ("TOKEN", ""),
    ],
)
def test_rejects_public_keys_and_unsafe_values(env_file, name, value):
    with pytest.raises(LocalEnvError):
        upsert_local_secret(env_file, name, value)
    assert not env_file.exists()


def test_rejects_tracked_unignored_and_symlink_targets(env_file):
    env_file.write_text("TOKEN=before\n")
    subprocess.run(["git", "add", "-f", str(env_file)], cwd=env_file.parent, check=True)
    with pytest.raises(LocalEnvError):
        upsert_local_secret(env_file, "TOKEN", "after")
    assert env_file.read_text() == "TOKEN=before\n"
    with pytest.raises(LocalEnvError):
        upsert_local_secret(env_file.parent / ".env.example", "TOKEN", "after")
    link = env_file.parent / ".env.link"
    link.symlink_to(env_file)
    with pytest.raises(LocalEnvError):
        upsert_local_secret(link, "TOKEN", "after")


def test_cli_never_echoes_values_from_stdin(env_file):
    script = Path(__file__).resolve().parents[1] / "scripts/secrets.py"
    secret = "synthetic-secret-not-for-output"
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "set",
            "--env-file",
            str(env_file),
            "--key",
            "TOKEN",
            "--stdin",
        ],
        input=secret,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert secret not in result.stdout + result.stderr
    assert dotenv_values(env_file)["TOKEN"] == secret
