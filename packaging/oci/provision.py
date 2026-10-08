#!/usr/bin/env python3
"""Create the approved free OCI runtime from an authenticated OCI Cloud Shell.

Default is read-only. --apply creates named project resources; never upgrades,
resizes, deletes, opens ingress or changes resources belonging to another app.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
from pathlib import Path

REGION = "sa-saopaulo-1"
NAME = "financial-interpreter"
TAG = {"managed-by": NAME}
DOCUMENT_SECRET = "ocid1.vaultsecret.oc1.sa-saopaulo-1.portfolio-example-52bc1dd4"


def cli(*args):
    result = subprocess.run(
        ["oci", "--region", REGION, "--max-retries", "0", *args],
        capture_output=True, text=True, check=False, timeout=120,
    )
    if result.returncode:
        # Metadata operations only; keep provider responses out of logs nonetheless.
        code = "unknown"
        try:
            error = json.loads(result.stderr[result.stderr.index("{"):])
            code = error.get("code", code)
            if "out of host capacity" in error.get("message", "").lower():
                code = "OutOfHostCapacity"
        except (ValueError, TypeError):
            pass
        raise RuntimeError(f"OCI {args[0]} {args[1]} failed ({code})")
    return json.loads(result.stdout or "{}").get("data", [])


def ensure(kind, compartment, name, *create_args):
    candidates = [
        x for x in cli(*kind, "list", "--compartment-id", compartment, "--all")
        if x.get("display-name", x.get("name")) == name
        and x.get("lifecycle-state") not in {"DELETED", "TERMINATED"}
    ]
    if len(candidates) > 1:
        raise RuntimeError(f"Duplicate resource: {name}")
    if candidates:
        value = candidates[0]
        if value.get("freeform-tags", {}).get("managed-by") != NAME:
            raise RuntimeError(f"Resource not owned by this provisioner: {name}")
        return value
    label = "--name" if kind == ("iam", "compartment") else "--display-name"
    print(f"Creating {kind[-1]}: {name}", flush=True)
    return cli(*kind, "create", "--compartment-id", compartment, label, name,
               "--freeform-tags", json.dumps(TAG), *create_args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--micro", action="store_true", help="Use a separate Always Free AMD 1 GB VM")
    parser.add_argument("--enable-docker-deploy", action="store_true",
                        help="New VM only: grant ocarun administrative Docker access (requires approval)")
    parser.add_argument("--ocpus", type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    tenancy = os.environ["OCI_TENANCY"]
    regions = cli("iam", "region-subscription", "list", "--tenancy-id", tenancy)
    if not any(r["region-name"] == REGION and r["is-home-region"] for r in regions):
        raise RuntimeError("Always Free requires the tenancy home region")
    compartments = [tenancy] + [x["id"] for x in cli(
        "iam", "compartment", "list", "--compartment-id", tenancy,
        "--compartment-id-in-subtree", "true", "--all") if x["lifecycle-state"] == "ACTIVE"]
    ads = cli("iam", "availability-domain", "list", "--compartment-id", tenancy)
    ad = ads[0]["name"]
    volume_gb = 0
    instances = []
    shape = "VM.Standard.E2.1.Micro" if args.micro else "VM.Standard.A1.Flex"
    for compartment in compartments:
        volumes = cli("bv", "volume", "list", "--compartment-id", compartment, "--all")
        for zone in ads:
            volumes += cli("bv", "boot-volume", "list", "--compartment-id", compartment,
                           "--availability-domain", zone["name"], "--all")
        volume_gb += sum(x["size-in-gbs"] for x in volumes if x["lifecycle-state"] != "TERMINATED")
        instances += [x for x in cli("compute", "instance", "list", "--compartment-id", compartment, "--all")
                if x["lifecycle-state"] != "TERMINATED"]
    existing = [x for x in instances if x.get("freeform-tags", {}).get("managed-by") == NAME]
    if len(existing) > 1:
        raise RuntimeError("Multiple project instances; review quota before provisioning")
    if existing and args.enable_docker_deploy:
        raise RuntimeError("Docker bootstrap cannot modify an existing instance")
    if existing and existing[0]["shape"] != shape:
        raise RuntimeError("Existing instance shape differs; no implicit replacement")
    if existing and not args.micro and (existing[0]["shape-config"]["ocpus"] != args.ocpus
                     or existing[0]["shape-config"]["memory-in-gbs"] != args.ocpus * 6):
        raise RuntimeError("Existing instance shape differs; no implicit resize")
    same_shape = [x for x in instances if x["shape"] == shape]
    if args.micro and len(same_shape) + (0 if existing else 1) > 2:
        raise RuntimeError("Would exceed two Always Free AMD instances")
    if not args.micro and same_shape and len(existing) != len(same_shape):
        raise RuntimeError("A1 quota already used by another application; stop without provisioning")
    if volume_gb + (0 if existing else 50) > 200:
        raise RuntimeError("Would exceed Always Free storage")
    print(json.dumps({"region": REGION, "shape": shape, "ocpus": 0.125 if args.micro else args.ocpus,
                      "memory_gb": 1 if args.micro else args.ocpus * 6, "boot_gb": 50, "existing_volume_gb": volume_gb,
                      "public_ingress": False, "apply": args.apply}))
    if not args.apply:
        return
    compartment = ensure(("iam", "compartment"), tenancy, NAME,
                         "--description", "Financial Interpreter runtime")['id']
    vcn = ensure(("network", "vcn"), compartment, "fi-runtime",
                 "--cidr-blocks", '["10.42.0.0/16"]')
    gateway = ensure(("network", "internet-gateway"), compartment, "fi-egress",
                     "--vcn-id", vcn["id"], "--is-enabled", "true")
    route = ensure(("network", "route-table"), compartment, "fi-egress",
                   "--vcn-id", vcn["id"], "--route-rules", json.dumps([
                       {"destination": "0.0.0.0/0", "destinationType": "CIDR_BLOCK",
                        "networkEntityId": gateway["id"]}]))
    egress = [{"destination": "0.0.0.0/0", "protocol": "6",
               "tcpOptions": {"destinationPortRange": {"min": p, "max": p}}}
              for p in (80, 443, 5432, 6543)]
    security = ensure(("network", "security-list"), compartment, "fi-no-ingress",
                      "--vcn-id", vcn["id"], "--ingress-security-rules", "[]",
                      "--egress-security-rules", json.dumps(egress))
    subnet = ensure(("network", "subnet"), compartment, "fi-runtime",
                    "--vcn-id", vcn["id"], "--cidr-block", "10.42.1.0/24",
                    "--route-table-id", route["id"], "--security-list-ids", json.dumps([security["id"]]))
    # Dynamic group is limited to the compartment created exclusively for this app.
    group_name = "fi-runtime"
    groups = [g for g in cli("iam", "dynamic-group", "list", "--compartment-id", tenancy, "--all") if g["name"] == group_name]
    rule = "ALL {instance.compartment.id = '" + compartment + "'}"
    if groups:
        # List returns summaries with matching-rule=null; inspect the full resource.
        group = cli("iam", "dynamic-group", "get", "--dynamic-group-id", groups[0]["id"])
        if len(groups) != 1 or group["matching-rule"] != rule:
            raise RuntimeError("Existing dynamic group differs; no overwrite")
    else:
        cli("iam", "dynamic-group", "create", "--compartment-id", tenancy,
            "--name", group_name, "--description", NAME, "--matching-rule", rule)
    statements = [
        f"Allow dynamic-group {group_name} to read secret-bundles in tenancy where target.secret.id = '{DOCUMENT_SECRET}'",
        f"Allow dynamic-group {group_name} to manage objects in compartment id {compartment} where target.bucket.name = 'fi-document-staging'",
        f"Allow dynamic-group {group_name} to read objects in compartment id {compartment} where target.bucket.name = 'fi-runtime-artifacts'",
        f"Allow dynamic-group {group_name} to use instance-agent-command-execution-family in compartment id {compartment} where request.instance.id = target.instance.id",
    ]
    policies = [p for p in cli("iam", "policy", "list", "--compartment-id", tenancy, "--all") if p["name"] == group_name]
    if policies:
        policy = cli("iam", "policy", "get", "--policy-id", policies[0]["id"])
        if len(policies) != 1 or set(policy["statements"]) != set(statements):
            raise RuntimeError("Existing IAM policy differs; no overwrite")
    else:
        cli("iam", "policy", "create", "--compartment-id", tenancy, "--name", group_name,
            "--description", NAME, "--statements", json.dumps(statements))
    namespace = cli("os", "ns", "get", "--compartment-id", tenancy)
    buckets = cli("os", "bucket", "list", "--compartment-id", compartment, "--namespace-name", namespace, "--all")
    for name in ("fi-document-staging", "fi-runtime-artifacts"):
        matches = [b for b in buckets if b["name"] == name]
        if matches:
            bucket = cli("os", "bucket", "get", "--namespace-name", namespace, "--bucket-name", name)
            if bucket.get("freeform-tags", {}).get("managed-by") != NAME or bucket["public-access-type"] != "NoPublicAccess":
                raise RuntimeError("Existing bucket ownership or privacy differs; no overwrite")
        else:
            cli("os", "bucket", "create", "--compartment-id", compartment, "--namespace-name", namespace,
                "--name", name, "--public-access-type", "NoPublicAccess", "--storage-tier", "Standard",
                "--freeform-tags", json.dumps(TAG))
    images = cli("compute", "image", "list", "--compartment-id", tenancy,
                 "--operating-system", "Canonical Ubuntu", "--operating-system-version", "24.04",
                 "--shape", shape, "--sort-by", "TIMECREATED", "--sort-order", "DESC", "--limit", "1")
    if not images:
        raise RuntimeError("No compatible Ubuntu image available")
    shape_options = [] if args.micro else [
        "--shape-config", json.dumps({"ocpus": args.ocpus, "memoryInGBs": args.ocpus * 6})]
    cloud_init = """#cloud-config
package_update: true
packages: [docker.io, docker-compose-v2, python3-venv]
ssh_pwauth: false
runcmd:
  - [systemctl, enable, --now, docker]
"""
    if args.enable_docker_deploy:
        # Docker can mount the host filesystem: this is administrative access,
        # explicitly opt-in, not a claim of command-level privilege isolation.
        cloud_init += """write_files:
  - path: /etc/sudoers.d/fi-docker-deploy
    owner: root:root
    permissions: '0440'
    content: |
      ocarun ALL=(root) NOPASSWD: /usr/bin/docker
"""
    if not existing:
        print("Requesting Always Free VM; no automatic retry or paid fallback", flush=True)
        instance = cli("compute", "instance", "launch", "--compartment-id", compartment,
            "--availability-domain", ad, "--display-name", "fi-runtime", "--shape", shape,
            *shape_options,
            "--source-details", json.dumps({"sourceType": "image", "imageId": images[0]["id"], "bootVolumeSizeInGBs": 50}),
            "--subnet-id", subnet["id"], "--assign-public-ip", "true",
            "--metadata", json.dumps({"user_data": base64.b64encode(cloud_init.encode()).decode()}),
            "--agent-config", json.dumps({"pluginsConfig": [{"name": "Compute Instance Run Command", "desiredState": "ENABLED"}]}),
            "--freeform-tags", json.dumps(TAG))
    else:
        instance = existing[0]
    output = {"compartment_id": compartment, "instance_id": instance["id"], "namespace": namespace}
    destination = Path.home() / ".config/financial-interpreter/oci-runtime.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(output, indent=2) + "\n")
    print("Project resources provisioned; metadata saved. No application deployed yet.")


if __name__ == "__main__":
    main()
