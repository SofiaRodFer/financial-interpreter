"""Opt-in real TLS/proxy test: CADDY_BINARY=/path/to/caddy pytest this file."""
import json
import os
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pytest

CADDY = os.getenv('CADDY_BINARY')
pytestmark = pytest.mark.skipif(not CADDY, reason='requires a verified Caddy binary')
ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as connection:
        connection.bind(('127.0.0.1', 0))
        return connection.getsockname()[1]


def test_real_tls_proxy_preserves_auth_and_limits_uploads(tmp_path):
    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):
            status = 200 if (self.path == '/healthz' or
                             self.headers.get('Authorization') == 'Bearer synthetic') else 401
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b'{}')

        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length', '0')))
            self.do_GET()

        def log_message(self, *_args):
            pass

    backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    port, http_port = free_port(), free_port()
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                    '-keyout', str(key), '-out', str(cert), '-days', '1',
                    '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1'],
                   check=True, capture_output=True)
    # Change only addresses and certificate source; exercise the production routes/limits.
    config = (ROOT / 'packaging/containers/Caddyfile').read_text()
    config = config.replace('admin off', f'admin off\n http_port {http_port}\n skip_install_trust')
    config = config.replace('{$FI_API_DOMAIN} {', f'127.0.0.1:{port} {{\n tls {cert} {key}', 1)
    config = config.replace('127.0.0.1:8080', f'127.0.0.1:{backend.server_port}')
    path = tmp_path / 'Caddyfile'
    path.write_text(config)
    env = {**os.environ, 'XDG_DATA_HOME': str(tmp_path / 'data'),
           'XDG_CONFIG_HOME': str(tmp_path / 'config'), 'FI_PROXY_BIND': '127.0.0.1', 'FI_API_DOMAIN': f'127.0.0.1:{http_port}'}
    with (tmp_path / 'proxy.log').open('wb') as log:
        process = subprocess.Popen([CADDY, 'run', '--config', str(path), '--adapter', 'caddyfile'],
                                   stdout=log, stderr=log, env=env)
        context = ssl.create_default_context(cafile=str(cert))
        def request(path, *, token=False, data=None):
            headers = {'Authorization': 'Bearer synthetic'} if token else {}
            try:
                with urlopen(Request(f'https://127.0.0.1:{port}{path}', headers=headers,
                                     data=data), context=context, timeout=10) as response:
                    return response.status, response.headers
            except HTTPError as error:
                return error.code, error.headers
        try:
            for _ in range(60):
                try:
                    if request('/healthz')[0] == 200:
                        break
                except URLError:
                    time.sleep(.1)
            else:
                pytest.fail('HTTPS proxy did not start')
            assert request('/api/transactions')[0] == 401
            status, headers = request('/api/transactions', token=True)
            assert status == 200
            assert headers['X-Content-Type-Options'] == 'nosniff'
            assert headers['Strict-Transport-Security'] == 'max-age=3600'
            assert request('/')[0] == 404
            # urllib sends the entire body before reading the response and can lose
            # an early 413 to BrokenPipe on faster Linux runners. curl reads while
            # uploading, as a real browser does; still require the actual TLS 413.
            oversized = tmp_path / 'oversized.bin'
            oversized.write_bytes(b'x' * (23 * 1024 * 1024))
            upload = subprocess.run(
                ['curl', '--silent', '--show-error', '--max-time', '20', '--http1.1',
                 '--cacert', str(cert), '--output', '/dev/null', '--write-out', '%{http_code}',
                 '--header', 'Authorization: Bearer synthetic', '--data-binary', '@' + str(oversized),
                 f'https://127.0.0.1:{port}/api/upload'],
                capture_output=True, text=True, check=True,
            )
            assert upload.stdout == '413'
        finally:
            process.terminate()
            process.wait(timeout=10)
            backend.shutdown()
            backend.server_close()
    production = subprocess.run([CADDY, 'adapt', '--config',
                                 str(ROOT / 'packaging/containers/Caddyfile')],
                                env={**env, 'FI_API_DOMAIN': 'api.example.test'},
                                check=True, capture_output=True, text=True)
    adapted = json.loads(production.stdout)
    assert all(address.startswith('127.0.0.1:')
               for server in adapted['apps']['http']['servers'].values()
               for address in server['listen'])
