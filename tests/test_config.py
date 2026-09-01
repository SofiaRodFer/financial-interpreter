import os
import unittest
from unittest.mock import patch

from financial_interpreter.config import Settings


class ConfigTests(unittest.TestCase):
    def test_legacy_database_worksheet_env_is_migrated_to_transacoes(self):
        with patch.dict(os.environ, {"GOOGLE_WORKSHEET": "database"}, clear=False):
            self.assertEqual(Settings.from_env().google_worksheet, "Transacoes")


if __name__ == "__main__":
    unittest.main()
