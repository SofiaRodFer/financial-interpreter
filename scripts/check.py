#!/usr/bin/env python3
"""Run local tests against disposable data without loading user credentials."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

with TemporaryDirectory(prefix="fi-check-") as directory:
    root = Path(directory)
    env = dict(
        os.environ,
        PYTHON_DOTENV_DISABLED="1",
        FINANCIAL_INTERPRETER_ENV_FILE=os.devnull,
        APP_RUNTIME_MODE="local",
        RUN_POSTGRES_INTEGRATION_TESTS="0",
        FINANCIAL_DATABASE_PATH=str(root / "finance.sqlite3"),
        FINANCIAL_DOCUMENT_DATABASE_PATH=str(root / "documents.sqlite3"),
        FINANCIAL_DOCUMENTS_PATH=str(root / "blobs"),
        PLAYWRIGHT_USER_DATA_DIR=str(root / "browser-profile"),
        GOOGLE_CREDENTIALS_FILE=str(root / "no-google-credentials.json"),
        GOOGLE_DRIVE_TEST_CLIENT_FILE=str(root / "no-drive-client.json"),
        MEU_PLUGGY_EMAIL="",
        MEU_PLUGGY_PASSWORD="",
        PLUGGY_CLIENT_ID="",
        PLUGGY_CLIENT_SECRET="",
        PLUGGY_ITEM_IDS="",
        GOOGLE_SHEETS_ID="",
    )
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *sys.argv[1:]],
        env=env,
        cwd=Path(__file__).resolve().parents[1],
        check=False,
    )
raise SystemExit(result.returncode)
