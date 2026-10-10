import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('oci_deploy', Path(__file__).resolve().parents[1] / 'packaging/oci/deploy.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
IMAGE = 'ghcr.io/sofiarodfer/financial-interpreter@sha256:' + 'a' * 64
CONFIG = {'python': '/opt/fi/python', 'runtime_env': '/opt/fi/runtime.env', 'postgres_ca': '/opt/fi/ca.crt', 'state_dir': '/opt/fi/state', 'registry_secret_ocid': 'ocid1.vaultsecret.oc1.synthetic-reference'}
META = {'instance_id': 'instance', 'compartment_id': 'compartment', 'namespace': 'synthetic-namespace'}
INSTANCE = {'display-name': 'fi-runtime', 'compartment-id': 'compartment', 'freeform-tags': {'managed-by': 'financial-interpreter'}, 'lifecycle-state': 'RUNNING'}


@pytest.mark.parametrize('change', [{'display-name': 'menTi'}, {'compartment-id': 'other'}, {'freeform-tags': {}}, {'lifecycle-state': 'STOPPED'}])
def test_rejects_other_or_inactive_instances(change):
    calls = []
    def cli(*args):
        calls.append(args)
        return {**INSTANCE, **change}
    with pytest.raises(ValueError):
        module.submit(cli, META, IMAGE, CONFIG)
    assert len(calls) == 1


@pytest.mark.parametrize('image', ['ghcr.io/other/app@sha256:' + 'a' * 64, 'ghcr.io/sofiarodfer/financial-interpreter:stable', IMAGE + '\n'])
def test_digest_required(image):
    with pytest.raises(ValueError):
        module.deployment_script(image, CONFIG)


def test_dispatch_is_public_only_and_uses_existing_vault_rollback_deployer():
    import json
    calls = []
    uploaded = []
    def cli(*args):
        calls.append(args)
        if args[0] == 'compute':
            return INSTANCE
        if args[:3] == ('os', 'bucket', 'get'):
            return {'public-access-type': 'NoPublicAccess', 'compartment-id': 'compartment', 'freeform-tags': {'managed-by': 'financial-interpreter'}}
        if args[:3] == ('os', 'object', 'put'):
            uploaded.append(Path(args[args.index('--file') + 1]).read_text())
            return {}
        return {'id': 'command'}
    assert module.submit(cli, META, IMAGE, CONFIG) == 'command'
    command = calls[-1]
    content = json.loads(command[command.index('--content') + 1])
    assert content['output'] == {'outputType': 'TEXT'}
    script = uploaded[0]
    assert content['source']['sourceType'] == 'OBJECT_STORAGE_TUPLE'
    assert content['source']['namespaceName'] == 'synthetic-namespace'
    assert content['source']['bucketName'] == 'fi-runtime-artifacts'
    import hashlib
    assert content['source']['objectName'] == 'deploy/' + hashlib.sha256(uploaded[0].encode()).hexdigest() + '.sh'
    assert 'deploy_vault.py' in script
    assert 'capture_output=True' in script
    assert json.loads(command[command.index('--target') + 1]) == {'instanceId': 'instance'}
    compile(script.split('\n', 1)[1].rsplit('FI_DEPLOY', 1)[0], '<dispatch>', 'exec')


@pytest.mark.parametrize('exit_code', [0, 1])
def test_remote_wrapper_hides_child_output_and_removes_uploaded_files(tmp_path, exit_code):
    import subprocess
    import sys
    interpreter = tmp_path / 'python'
    evidence = tmp_path / 'deployment-path'
    interpreter.write_text(f'''#!{sys.executable}
from pathlib import Path
import sys
Path({str(evidence)!r}).write_text(sys.argv[1])
assert Path(sys.argv[1]).is_file()
assert Path(sys.argv[1]).with_name('compose.yaml').is_file()
print('synthetic-sensitive-provider-output')
raise SystemExit({exit_code})
''')
    interpreter.chmod(0o700)
    script = module.deployment_script(IMAGE, {**CONFIG, 'python': str(interpreter)})
    result = subprocess.run(['bash'], input=script, text=True, capture_output=True, timeout=10, check=False)
    assert result.returncode == exit_code
    assert 'synthetic-sensitive-provider-output' not in result.stdout + result.stderr
    assert not Path(evidence.read_text()).parent.exists()
    assert 'Deployment healthy' in result.stdout if exit_code == 0 else 'Deployment failed' in result.stdout


@pytest.mark.parametrize('change', [{'public-access-type': 'ObjectRead'}, {'compartment-id': 'other'}, {'freeform-tags': {}}])
def test_refuses_upload_to_public_or_unowned_bucket(change):
    calls = []
    def cli(*args):
        calls.append(args)
        if args[0] == 'compute':
            return INSTANCE
        return {'public-access-type': 'NoPublicAccess', 'compartment-id': 'compartment', 'freeform-tags': {'managed-by': 'financial-interpreter'}, **change}
    with pytest.raises(ValueError):
        module.submit(cli, META, IMAGE, CONFIG)
    assert len(calls) == 2


@pytest.mark.parametrize('state,code,success', [
    ('ACCEPTED', None, False), ('IN_PROGRESS', None, False),
    ('SUCCEEDED', 0, True), ('SUCCEEDED', None, False),
    ('SUCCEEDED', 1, False), ('FAILED', 0, False), ('SUCCEEDED', False, False),
])
def test_status_reads_execution_and_never_exposes_provider_output(state, code, success):
    calls = []
    def cli(*args):
        calls.append(args)
        return {'lifecycle-state': state, 'content': {
            'exit-code': code, 'text': 'synthetic-secret', 'message': 'synthetic-secret'}}
    result = module.execution_status(cli, META, 'command')
    assert result == {'state': state, 'exit_code': code, 'succeeded': success}
    assert calls == [('instance-agent', 'command-execution', 'get',
                      '--instance-id', 'instance', '--command-id', 'command')]
    assert 'synthetic-secret' not in str(result)


@pytest.mark.parametrize('state,code,expected_exit', [
    ('IN_PROGRESS', None, None), ('SUCCEEDED', 0, None), ('FAILED', 1, 1),
])
def test_status_cli_reports_only_execution_evidence(tmp_path, monkeypatch, capsys, state, code, expected_exit):
    import json
    import sys
    metadata = tmp_path / 'metadata.json'
    metadata.write_text(json.dumps(META))
    def cli(*args):
        assert args[:3] == ('instance-agent', 'command-execution', 'get')
        return {'lifecycle-state': state, 'content': {'exit-code': code, 'text': 'synthetic-secret'}}
    monkeypatch.setattr(module.runpy, 'run_path', lambda path: {'cli': cli})
    monkeypatch.setattr(sys, 'argv', ['deploy.py', '--metadata', str(metadata), '--command-id', 'command'])
    if expected_exit is None:
        module.main()
    else:
        with pytest.raises(SystemExit) as error:
            module.main()
        assert error.value.code == expected_exit
    output = capsys.readouterr()
    assert json.loads(output.out) == {'state': state, 'exit_code': code, 'succeeded': state == 'SUCCEEDED'}
    assert 'synthetic-secret' not in output.out + output.err
