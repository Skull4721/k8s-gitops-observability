"""Chart checks that don't need helm: values files against the schema, no
secrets in values, sane defaults."""

from __future__ import annotations

import copy
import json
import subprocess

import jsonschema
import pytest

from k8spolicy.checks import find_secret_values
from tests.conftest import CHART, REPO, load_yaml

SCHEMA = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
BASE = load_yaml(CHART / "values.yaml")


def merged(overrides: dict) -> dict:
    def merge(a, b):
        out = copy.deepcopy(a)
        for k, v in b.items():
            out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
        return out

    return merge(BASE, overrides)


ENVS = {name: merged(load_yaml(CHART / f"values-{name}.yaml")) for name in ("dev", "prod")}


def schema_errors(values: dict) -> list[str]:
    return [e.message for e in jsonschema.Draft7Validator(SCHEMA).iter_errors(values)]


def test_schema_is_valid_json_schema():
    jsonschema.Draft7Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("env", ["default", "dev", "prod"])
def test_values_match_schema(env):
    values = BASE if env == "default" else ENVS[env]
    assert schema_errors(values) == []


@pytest.mark.parametrize(
    "override",
    [
        {"api": {"image": {"tag": "latest"}}},
        {"api": {"replicas": 3}},  # typo of replicaCount
        {"containerSecurityContext": {"allowPrivilegeEscalation": True}},
        {"podSecurityContext": {"runAsNonRoot": False}},
        {"migrations": {"hookEvents": "post-delete"}},
        {"web": {"port": 80}},  # privileged port
        {"externalDatabase": {"cidr": "10.0.0.1"}},
    ],
)
def test_schema_rejects_bad_values(override):
    assert schema_errors(merged(override))


@pytest.mark.parametrize("name", ["values.yaml", "values-dev.yaml", "values-prod.yaml"])
def test_no_secret_values_committed(name):
    assert find_secret_values(load_yaml(CHART / name)) == []


def test_prod_uses_external_db_existing_secret_and_pre_install_migrations():
    prod = ENVS["prod"]
    assert prod["postgresql"]["enabled"] is False
    assert prod["secrets"]["existingSecret"]
    assert prod["migrations"]["hookEvents"] == "pre-install,pre-upgrade"
    assert prod["externalDatabase"]["cidr"]
    assert prod["ingress"]["tls"]["enabled"] is True
    assert prod["api"]["autoscaling"]["minReplicas"] >= 2
    assert prod["web"]["replicaCount"] >= 2


def test_dev_images_are_local_and_never_pulled():
    for comp in ("api", "web"):
        image = ENVS["dev"][comp]["image"]
        assert image["pullPolicy"] == "Never"
        assert image["tag"] not in ("", "latest")


def test_chart_metadata():
    chart = load_yaml(CHART / "Chart.yaml")
    assert chart["apiVersion"] == "v2"
    assert chart["name"] == "fleet-dvir"
    assert chart["appVersion"]


def test_templates_never_reference_latest():
    for path in (CHART / "templates").glob("*"):
        assert ":latest" not in path.read_text(), path


@pytest.mark.parametrize("script", sorted((REPO / "scripts").glob("*.sh")), ids=lambda p: p.name)
def test_shell_scripts_have_valid_syntax(script):
    result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert script.read_text().startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in script.read_text()


def test_metrics_patch_targets_fleet_dvir_files():
    patch = (REPO / "app-patches" / "0001-add-prometheus-metrics.patch").read_text()
    assert "+++ b/backend/app/main.py" in patch
    assert "+++ b/backend/requirements.txt" in patch
    assert "+prometheus-fastapi-instrumentator>=8.1,<9" in patch
    assert 'excluded_handlers=["/health", "/metrics"]' in patch
