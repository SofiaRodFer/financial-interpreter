#!/usr/bin/env python3
"""OCI host deployment: registry password stays in Vault and temporary RAM storage.

Requires the OCI SDK in the host bootstrap environment and the explicitly approved
ocarun sudo rule for /usr/bin/docker. Never accepts a token as a command argument.
"""
from __future__ import annotations

import argparse
import base64
import os
import platform
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


class DeploymentError(RuntimeError):
    pass


def registry_password(secret_ocid: str) -> str:
    import oci

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    client = oci.secrets.SecretsClient(config={}, signer=signer)
    bundle = client.get_secret_bundle(secret_id=secret_ocid).data.secret_bundle_content
    if bundle.content_type != 'BASE64':
        raise DeploymentError('Unsupported Vault content')
    value = base64.b64decode(bundle.content, validate=True).decode('utf-8')
    if not value.strip() or '\n' in value or '\r' in value:
        raise DeploymentError('Invalid registry credential')
    return value


def deploy(image: str, secret_ocid: str, runtime_env: Path, ca: Path, state: Path,
           *, ram_directory: Path = Path('/dev/shm')) -> None:
    if not runtime_env.is_file() or not ca.is_file():
        raise DeploymentError('Missing runtime configuration or CA')
    # Private directory on tmpfs: docker login writes config.json, which is removed
    # even when pull, health checks or rollback fail. No token goes into env/argv.
    with TemporaryDirectory(prefix='fi-registry-', dir=ram_directory) as temporary:
        root = Path(temporary)
        config = root / 'config'
        config.mkdir(mode=0o700)
        env = {**os.environ, 'FI_DOCKER_CONFIG': str(config), 'FI_DOCKER_SUDO': '1',
               'FI_RUNTIME_ENV': str(runtime_env.resolve()),
               'FI_POSTGRES_CA': str(ca.resolve()), 'FI_DEPLOY_STATE_DIR': str(state.resolve())}
        password = registry_password(secret_ocid)
        login = subprocess.run(
            ['sudo', '-n', '/usr/bin/docker', '--config', str(config),
             'login', 'ghcr.io', '--username', 'sofiarodfer', '--password-stdin'],
            input=password + '\n', text=True, capture_output=True, check=False, timeout=60,
            env=env,
        )
        del password
        if login.returncode:
            raise DeploymentError('Registry authentication failed')
        result = subprocess.run(
            ['bash', str(Path(__file__).with_name('deploy.sh')), image], env=env,
            capture_output=True, text=True, check=False,
        )
        if result.returncode:
            raise DeploymentError('Deployment failed; inspect service state without exposing credentials')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--registry-secret-ocid', required=True)
    parser.add_argument('--runtime-env', required=True, type=Path)
    parser.add_argument('--postgres-ca', required=True, type=Path)
    parser.add_argument('--state-dir', required=True, type=Path)
    args = parser.parse_args()
    if platform.system() != 'Linux':
        parser.error('Deployment requires Linux OCI')
    try:
        deploy(args.image, args.registry_secret_ocid, args.runtime_env, args.postgres_ca, args.state_dir)
    except Exception:  # noqa: BLE001 - provider/subprocess errors can contain credentials.
        parser.exit(1, 'Deploy não concluído; confira Vault, IAM, registry e estado dos serviços.\n')
    print('Deploy concluído; autenticação temporária removida da memória compartilhada.')


if __name__ == '__main__':
    main()
