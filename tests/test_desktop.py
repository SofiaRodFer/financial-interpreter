import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from financial_interpreter.entrypoints.desktop import _requested_port, _server_is_ready


class DesktopTests(unittest.TestCase):
    def test_readiness_connects_directly_to_local_server(self):
        class Health(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/api/health" else 404)
                self.end_headers()

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Health) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
                    self.assertTrue(_server_is_ready(server.server_port))
            finally:
                server.shutdown()
                thread.join()

    def test_uses_dynamic_port_when_no_port_was_requested(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(_requested_port())

    def test_honors_explicit_development_port(self):
        with patch.dict(os.environ, {"FINANCIAL_INTERPRETER_PORT": "8765"}, clear=True):
            self.assertEqual(_requested_port(), 8765)


if __name__ == "__main__":
    unittest.main()
