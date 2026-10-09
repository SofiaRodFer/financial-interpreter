#!/usr/bin/env python3
"""Deploy the HTTPS proxy on Linux after DNS and public ingress approval.

Does not change network rules, application containers or certificate volumes.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import platform
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def verify_https(domain: str) -> None:
    # Default trust store validates both the certificate chain and hostname.
    for path, expected in (('/healthz', 200), ('/api/transactions', 401), ('/', 404)):
        try:
            with urlopen(f'https://{domain}{path}', timeout=10) as response:
                status = response.status
        except HTTPError as error:
            status = error.code
        if status != expected:
            raise RuntimeError('Unexpected public API response')


def deploy(domain: str, state: Path, *, public: bool, sudo: bool) -> None:
    if not re.fullmatch(r'(?=.{1,253}$)[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', domain):
        raise ValueError('Expected a DNS hostname')
    if not public:
        raise ValueError('Public deployment requires explicit --public approval')
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / 'edge.lock').open('w') as lock, TemporaryDirectory(prefix='fi-edge-') as temporary:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        env_file = Path(temporary) / 'compose.env'
        env_file.write_text('FI_API_DOMAIN=' + json.dumps(domain) + '\nFI_PROXY_BIND="0.0.0.0"\n')
        env_file.chmod(0o600)
        docker = ['sudo', '-n', '/usr/bin/docker'] if sudo else ['docker']
        compose = [*docker, 'compose', '--env-file', str(env_file), '-f',
                   str(Path(__file__).with_name('compose.edge.yaml').resolve())]

        def run(*args: str) -> str:
            return subprocess.run([*compose, *args], check=True, capture_output=True,
                                  text=True, timeout=240).stdout.strip()

        run('config', '--quiet')
        existing = bool(run('ps', '-aq'))
        # Pull before interrupting an existing proxy. Never delete its data volume.
        run('pull', 'proxy')
        try:
            run('up', '-d', '--wait', '--wait-timeout', '60')
            deadline = time.monotonic() + 180
            while True:
                try:
                    verify_https(domain)
                    break
                except (URLError, TimeoutError, OSError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError('HTTPS certificate or reachability not ready') from None
                    time.sleep(5)
        except Exception:
            if not existing:
                run('down')
            raise
        (state / 'https-domain').write_text(domain + '\n')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--domain', required=True)
    parser.add_argument('--state-dir', required=True, type=Path)
    parser.add_argument('--public', action='store_true')
    parser.add_argument('--sudo', action='store_true')
    args = parser.parse_args()
    if platform.system() != 'Linux':
        parser.error('Deployment requires the Linux host')
    try:
        deploy(args.domain, args.state_dir, public=args.public, sudo=args.sudo)
    except Exception:  # noqa: BLE001 - suppress subprocess/provider output at CLI boundary.
        parser.exit(1, 'HTTPS deployment not verified; inspect DNS, ingress and proxy state.\n')
    print('HTTPS verified: trusted TLS, health 200, unauthenticated API 401, root 404.')


if __name__ == '__main__':
    main()
