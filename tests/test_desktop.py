import os
import unittest
from unittest.mock import patch

from financial_interpreter.entrypoints.desktop import _requested_port


class DesktopTests(unittest.TestCase):
    def test_uses_dynamic_port_when_no_port_was_requested(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(_requested_port())

    def test_honors_explicit_development_port(self):
        with patch.dict(os.environ, {"FINANCIAL_INTERPRETER_PORT": "8765"}, clear=True):
            self.assertEqual(_requested_port(), 8765)


if __name__ == "__main__":
    unittest.main()
