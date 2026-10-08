import os
import unittest
from unittest.mock import patch

from financial_interpreter.bootstrap.settings import Settings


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

    def test_hosted_auth_configuration_is_read_from_environment(self):
        with patch.dict(
            os.environ,
            {
                "APP_RUNTIME_MODE": "hosted",
                "SUPABASE_AUTH_URL": "https://synthetic-project.supabase.co",
                "SUPABASE_AUTH_ISSUER": "https://synthetic-project.supabase.co/auth/v1",
                "SUPABASE_AUTH_PUBLISHABLE_KEY": "synthetic-publishable-key",
            },
            clear=False,
        ):
            settings = Settings.from_env()

        self.assertEqual(settings.runtime_mode, "hosted")
        self.assertEqual(settings.supabase_auth_url, "https://synthetic-project.supabase.co")
        self.assertEqual(
            settings.supabase_auth_issuer,
            "https://synthetic-project.supabase.co/auth/v1",
        )
        self.assertEqual(settings.supabase_auth_publishable_key, "synthetic-publishable-key")


if __name__ == "__main__":
    unittest.main()
