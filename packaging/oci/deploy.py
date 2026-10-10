#!/usr/bin/env python3
"""Submit an immutable deployment to this project's OCI agent; no SSH or secrets."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

IMAGE = re.compile(r'ghcr\.io/sofiarodfer/financial-interpreter@sha256:[a-f0-9]{64}')
FILES = ('deploy_vault.py', 'deploy.sh', 'compose.yaml')


def deployment_script(image: str, config: dict) -> str:
    if not IMAGE.fullmatch(image):
        raise ValueError('A project image digest is required')
    for name in ('python', 'runtime_env', 'postgres_ca', 'state_dir'):
        value = config[name]
        if not isinstance(value, str) or not value.startswith('/') or '\n' in value:
            raise ValueError('Explicit absolute host paths are required')
    ref = config['registry_secret_ocid']
    if not isinstance(ref, str) or not re.fullmatch(r'ocid1\.vaultsecret\.[A-Za-z0-9._-]{10,512}', ref):
        raise ValueError('Registry Vault reference required')
    root = Path(__file__).resolve().parents[1] / 'containers'
    files = {name: base64.b64encode((root / name).read_bytes()).decode() for name in FILES}
    # JSON/base64 are embedded as Python literals, never interpolated into shell code.
    arguments = [config['python'], 'deploy_vault.py', '--image', image,
                 '--registry-secret-ocid', ref, '--runtime-env', config['runtime_env'],
                 '--postgres-ca', config['postgres_ca'], '--state-dir', config['state_dir']]
    return "python3 - <<'FI_DEPLOY'\n" + f'''import base64, subprocess, tempfile
from pathlib import Path
files = {files!r}
args = {arguments!r}
with tempfile.TemporaryDirectory(prefix='fi-deploy-') as temporary:
    root = Path(temporary)
    for name, content in files.items():
        (root / name).write_bytes(base64.b64decode(content))
    args[1] = str(root / args[1])
    result = subprocess.run(args, capture_output=True, check=False)
    print('Deployment healthy' if result.returncode == 0 else 'Deployment failed; inspect service state')
    raise SystemExit(result.returncode)
FI_DEPLOY
'''


def submit(cli, metadata: dict, image: str, config: dict) -> str:
    instance = cli('compute', 'instance', 'get', '--instance-id', metadata['instance_id'])
    if (instance.get('display-name') != 'fi-runtime'
        or instance.get('compartment-id') != metadata['compartment_id']
        or instance.get('freeform-tags', {}).get('managed-by') != 'financial-interpreter'
        or instance.get('lifecycle-state') != 'RUNNING'):
        raise ValueError('Refusing to deploy outside the running project instance')
    script = deployment_script(image, config)
    namespace = metadata['namespace']
    bucket = cli('os', 'bucket', 'get', '--namespace-name', namespace, '--bucket-name', 'fi-runtime-artifacts')
    if (bucket.get('public-access-type') != 'NoPublicAccess'
        or bucket.get('compartment-id') != metadata['compartment_id']
        or bucket.get('freeform-tags', {}).get('managed-by') != 'financial-interpreter'):
        raise ValueError('Refusing an unowned or public artifact bucket')
    object_name = 'deploy/' + hashlib.sha256(script.encode()).hexdigest() + '.sh'
    with TemporaryDirectory(prefix='fi-command-') as temporary:
        source = Path(temporary) / 'deploy.sh'
        source.write_text(script)
        cli('os', 'object', 'put', '--namespace-name', namespace,
            '--bucket-name', 'fi-runtime-artifacts', '--name', object_name,
            '--file', str(source), '--force')
    uri = ('https://objectstorage.sa-saopaulo-1.oraclecloud.com/n/' + quote(namespace, safe='')
           + '/b/fi-runtime-artifacts/o/' + quote(object_name, safe=''))
    command = cli('instance-agent', 'command', 'create',
                  '--compartment-id', metadata['compartment_id'],
                  '--display-name', 'fi-container-deploy', '--timeout-in-seconds', '900',
                  '--target', json.dumps({'instanceId': metadata['instance_id']}),
                  '--content', json.dumps({'source': {'sourceType': 'OBJECT_STORAGE_URI', 'sourceUri': uri}, 'output': {'outputType': 'TEXT'}}))
    return command['id']


def execution_status(cli, metadata: dict, command_id: str) -> dict:
    """Read the instance execution, not the command submission; never expose logs."""
    execution = cli('instance-agent', 'command-execution', 'get',
                    '--instance-id', metadata['instance_id'], '--command-id', command_id)
    state = execution.get('lifecycle-state')
    code = (execution.get('content') or {}).get('exit-code')
    return {'state': state, 'exit_code': code,
            'succeeded': state == 'SUCCEEDED' and type(code) is int and code == 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--host-config', type=Path, help='Public paths and registry secret OCID only')
    parser.add_argument('--image')
    parser.add_argument('--command-id', help='Check execution status without printing command output')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        metadata = json.loads(args.metadata.read_text())
        if args.command_id:
            if args.apply or args.image or args.host_config:
                raise ValueError('Status cannot submit a deployment')
            cli = runpy.run_path(str(Path(__file__).with_name('provision.py')))['cli']
            result = execution_status(cli, metadata, args.command_id)
            print(json.dumps(result))
            if result['state'] in ('FAILED', 'TIMED_OUT', 'CANCELED') or (
                result['state'] == 'SUCCEEDED' and not result['succeeded']
            ):
                raise SystemExit(1)
            return
        if not args.image or not args.host_config:
            raise ValueError('Image and host configuration required for deployment')
        config = json.loads(args.host_config.read_text())
        deployment_script(args.image, config)
        if not args.apply:
            print('Deployment validated; no OCI command submitted. Add --apply to deploy.')
            return
        cli = runpy.run_path(str(Path(__file__).with_name('provision.py')))['cli']
        command_id = submit(cli, metadata, args.image, config)
        print(json.dumps({'command_id': command_id, 'instance_id': metadata['instance_id']}))
    except Exception:  # noqa: BLE001 - do not disclose provider/subprocess details.
        parser.exit(1, 'Deploy não enviado; confira identidade OCI, referências públicas e destino.\n')


if __name__ == '__main__':
    main()
