"""Registry credentials cannot escape temporary RAM storage during deployment."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    'deploy_vault', Path(__file__).resolve().parents[1] / 'packaging/containers/deploy_vault.py'
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize('failure', [None, 'login', 'deploy'])
def test_token_is_stdin_only_and_auth_files_are_cleaned_on_every_exit(tmp_path, monkeypatch, failure):
    token = 'synthetic-token-do-not-log'
    monkeypatch.setattr(module, 'registry_password', lambda ref: token)
    runtime = tmp_path / 'runtime.env'
    ca = tmp_path / 'public.crt'
    runtime.touch()
    ca.touch()
    config_paths = []
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert token not in str(args)
        assert token not in str(kwargs['env'])
        config = Path(kwargs['env']['FI_DOCKER_CONFIG'])
        assert config.stat().st_mode & 0o777 == 0o700
        config_paths.append(config)
        if 'login' in args:
            assert kwargs['input'] == token + '\n'
            (config / 'config.json').write_text(token)
            return SimpleNamespace(returncode=1 if failure == 'login' else 0)
        assert 'input' not in kwargs
        assert kwargs['env']['FI_DOCKER_SUDO'] == '1'
        return SimpleNamespace(returncode=1 if failure == 'deploy' else 0)

    monkeypatch.setattr(module.subprocess, 'run', run)
    if failure:
        with pytest.raises(module.DeploymentError) as error:
            module.deploy('synthetic-image', 'secret-reference', runtime, ca, tmp_path / 'state', ram_directory=tmp_path)
        assert token not in str(error.value)
    else:
        module.deploy('synthetic-image', 'secret-reference', runtime, ca, tmp_path / 'state', ram_directory=tmp_path)
    assert len(calls) == (1 if failure == 'login' else 2)
    assert all(not path.exists() for path in config_paths)
