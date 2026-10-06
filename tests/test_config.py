import os
import unittest
from unittest.mock import patch

from financial_interpreter.config import Settings


class ConfigTests(unittest.TestCase):
    def test_legacy_database_worksheet_env_is_migrated_to_transacoes(self):
        with patch.dict(os.environ, {"GOOGLE_WORKSHEET": "database"}, clear=False):
            self.assertEqual(Settings.from_env().google_worksheet, "Transacoes")

    def test_document_database_path_is_optional_and_configurable(self):
        with patch.dict(
            os.environ,
            {
                "FINANCIAL_DATABASE_PATH": "/tmp/financial.sqlite3",
                "FINANCIAL_DOCUMENT_DATABASE_PATH": "/tmp/documents.sqlite3",
            },
            clear=False,
        ):
            settings = Settings.from_env()
        self.assertEqual(str(settings.database_path), "/tmp/financial.sqlite3")
        self.assertEqual(str(settings.documents_database_path), "/tmp/documents.sqlite3")

        with patch.dict(
            os.environ,
            {"FINANCIAL_DOCUMENT_DATABASE_PATH": ""},
            clear=False,
        ):
            self.assertIsNone(Settings.from_env().documents_database_path)

    def test_drive_test_account_email_is_read_from_environment(self):
        with patch.dict(os.environ, {"GOOGLE_ACCOUNT_EMAIL": "drive-test@example.com"}, clear=False):
            self.assertEqual(Settings.from_env().google_account_email, "drive-test@example.com")


if __name__ == "__main__":
    unittest.main()
