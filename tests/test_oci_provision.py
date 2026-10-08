import importlib.util
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "provision", Path(__file__).resolve().parents[1] / "packaging/oci/provision.py"
)
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)


@pytest.mark.parametrize("case", ["other_region", "over_storage", "other_application", "preview"])
def test_free_tier_guards_prevent_resource_mutations(monkeypatch, case, capsys):
    monkeypatch.setenv("OCI_TENANCY", "synthetic-tenancy")
    monkeypatch.setattr(sys, "argv", ["provision"] + ([] if case == "preview" else ["--apply"]))

    def metadata(*args):
        assert not any(verb in args for verb in ("create", "launch", "update", "delete"))
        if args[:2] == ("iam", "region-subscription"):
            return [{"region-name": provision.REGION, "is-home-region": case != "other_region"}]
        if args[:2] == ("iam", "compartment"):
            return []
        if args[:2] == ("iam", "availability-domain"):
            return [{"name": "synthetic-ad"}]
        if args[:2] == ("bv", "volume"):
            return [{"size-in-gbs": 151 if case == "over_storage" else 47, "lifecycle-state": "AVAILABLE"}]
        if args[:2] == ("bv", "boot-volume"):
            return []
        if args[:2] == ("compute", "instance"):
            return ([{"shape": "VM.Standard.A1.Flex", "lifecycle-state": "RUNNING"}]
                    if case == "other_application" else [])
        pytest.fail("Unexpected OCI operation")

    monkeypatch.setattr(provision, "cli", metadata)
    if case == "preview":
        provision.main()
        assert '"apply": false' in capsys.readouterr().out
    else:
        with pytest.raises(RuntimeError):
            provision.main()


@pytest.mark.parametrize('micro_count,project_shape,admin', [
    (1, None, False), (2, None, False), (1, 'VM.Standard.A1.Flex', False),
    (1, 'VM.Standard.E2.1.Micro', True),
])
def test_micro_counts_other_apps_and_never_replaces_project_instance(monkeypatch, capsys, micro_count, project_shape, admin):
    monkeypatch.setenv('OCI_TENANCY', 'synthetic')
    monkeypatch.setattr(sys, 'argv', ['provision', '--micro'] + (['--enable-docker-deploy'] if admin else []))

    def metadata(*args):
        assert not any(verb in args for verb in ('create', 'launch', 'update', 'delete'))
        if args[:2] == ('iam', 'region-subscription'):
            return [{'region-name': provision.REGION, 'is-home-region': True}]
        if args[:2] == ('iam', 'availability-domain'):
            return [{'name': 'synthetic-ad'}]
        if args[:2] == ('compute', 'instance'):
            result = [{'shape': 'VM.Standard.E2.1.Micro', 'lifecycle-state': 'RUNNING'} for _ in range(micro_count)]
            if project_shape:
                result.append({'shape': project_shape, 'lifecycle-state': 'RUNNING', 'freeform-tags': provision.TAG})
            return result
        return []

    monkeypatch.setattr(provision, 'cli', metadata)
    if micro_count == 1 and project_shape is None:
        provision.main()
        assert 'VM.Standard.E2.1.Micro' in capsys.readouterr().out
    else:
        with pytest.raises(RuntimeError, match='exceed|differs|cannot modify'):
            provision.main()
