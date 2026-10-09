"""Failure boundaries for the independent HTTPS deployment."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'packaging/containers/deploy_edge.py'
spec = importlib.util.spec_from_file_location('fi_deploy_edge', SCRIPT)
edge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edge)


def test_public_flag_required_before_docker_or_state_creation(tmp_path):
    with pytest.raises(ValueError):
        edge.deploy('api.example.com', tmp_path / 'state', public=False, sudo=True)
    assert not (tmp_path / 'state').exists()


@pytest.mark.parametrize('existing', [False, True])
def test_failed_https_does_not_delete_certificates_or_touch_application(tmp_path, monkeypatch, existing):
    commands = []

    def docker(command, **kwargs):
        commands.append(command)
        assert 'compose.edge.yaml' in command[command.index('-f') + 1]
        settings = Path(command[command.index('--env-file') + 1]).read_text()
        assert 'FI_PROXY_BIND="0.0.0.0"' in settings
        return subprocess.CompletedProcess(command, 0, 'proxy-id' if existing and command[-2:] == ['ps', '-aq'] else '')

    monkeypatch.setattr(edge.subprocess, 'run', docker)
    monkeypatch.setattr(edge, 'verify_https', lambda _: (_ for _ in ()).throw(RuntimeError('wrong status')))
    with pytest.raises(RuntimeError):
        edge.deploy('api.example.com', tmp_path, public=True, sudo=True)
    assert any(command[-1] == 'down' for command in commands) == (not existing)
    assert not any('-v' in command for command in commands)
    assert not (tmp_path / 'https-domain').exists()


def test_verified_deploy_records_domain_and_removes_temporary_config(tmp_path, monkeypatch):
    files = []

    def docker(command, **kwargs):
        files.append(Path(command[command.index('--env-file') + 1]))
        return subprocess.CompletedProcess(command, 0, '')

    monkeypatch.setattr(edge.subprocess, 'run', docker)
    monkeypatch.setattr(edge, 'verify_https', lambda _: None)
    edge.deploy('api.example.com', tmp_path, public=True, sudo=False)
    assert (tmp_path / 'https-domain').read_text() == 'api.example.com\n'
    assert all(not path.exists() for path in files)
