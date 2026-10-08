"""Exercise deployment state and rollback without credentials or a Docker daemon."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "packaging/containers/deploy.sh"
IMAGE = "ghcr.io/sofiarodfer/financial-interpreter@sha256:"
pytestmark = pytest.mark.skipif(not shutil.which("flock"), reason="Linux deployment requires flock")


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("sudo_mode", [False, True])
def test_failed_promotion_restores_previous_image(tmp_path, failure, sudo_mode):
    state = tmp_path / "state"
    state.mkdir()
    old, new = IMAGE + "a" * 64, IMAGE + "b" * 64
    (state / "current-image").write_text(old + "\n")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    docker = binaries / "docker"
    docker.write_text('''#!/bin/sh
printf '%s %s\\n' "$FI_IMAGE" "$*" >> "$FI_DEPLOY_STATE_DIR/commands"
case "$*" in
  *" up "*)
    if [ "$FAIL_NEW" = yes ] && [ "$FI_IMAGE" = "$NEW_IMAGE" ]; then exit 1; fi;;
  *" ps -q "*) echo container;;
  inspect*) echo 'true 0';;
esac
''')
    docker.chmod(0o755)
    config = tmp_path / "docker-config"
    config.mkdir()
    sudo = binaries / "sudo"
    sudo.write_text('''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
assert args[:3] == ['-n', '/usr/bin/docker', '--config']
command = args[4:]
if command[0] == 'compose':
    assert command[1] == '--env-file'
    content = open(command[2]).read()
    forwarded = dict(line.split('=', 1) for line in content.splitlines())
    assert json.loads(forwarded['FI_IMAGE']) == os.environ['FI_IMAGE']
    assert 'synthetic-private-marker' not in content
    command = [command[0], *command[3:]]
raise SystemExit(subprocess.run([os.environ['TEST_DOCKER'], *command]).returncode)
''')
    sudo.chmod(0o755)
    sleep = binaries / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    result = subprocess.run(
        ["bash", str(SCRIPT), new], capture_output=True, text=True, check=False,
        env={**os.environ, "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
             "FI_RUNTIME_ENV": "/synthetic/runtime.env", "FI_POSTGRES_CA": "/synthetic/ca",
             "FI_DEPLOY_STATE_DIR": str(state), "NEW_IMAGE": new,
             "FAIL_NEW": "yes" if failure else "no",
             "FI_DOCKER_SUDO": "1" if sudo_mode else "0", "FI_DOCKER_CONFIG": str(config),
             "TEST_DOCKER": str(docker), "FI_PRIVATE_SECRET": "synthetic-private-marker"},
    )
    assert result.returncode == (1 if failure else 0), result.stderr
    assert (state / "current-image").read_text().strip() == (old if failure else new)
    commands = (state / "commands").read_text().splitlines()
    if failure:
        assert any(line.startswith(old) and " up " in line for line in commands)
    else:
        assert (state / "previous-image").read_text().strip() == old


def test_rejects_mutable_release_before_starting_services(tmp_path):
    result = subprocess.run(
        ["bash", str(SCRIPT), IMAGE.split("@")[0] + ":stable"],
        capture_output=True, text=True, check=False,
        env={**os.environ, "FI_RUNTIME_ENV": "synthetic", "FI_POSTGRES_CA": "synthetic",
             "FI_DEPLOY_STATE_DIR": str(tmp_path / "state")},
    )
    assert result.returncode == 2
    assert not (tmp_path / "state").exists()
