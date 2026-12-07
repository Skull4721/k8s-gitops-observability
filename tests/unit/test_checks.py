"""Unit tests for the workload policies, on synthetic manifests."""

from __future__ import annotations

import pytest

from k8spolicy import checks
from tests.factories import ALLOW_API, DEFAULT_DENY, LABELS, container, netpol, workload


def rules(violations):
    return sorted({v.rule for v in violations})


def test_good_deployment_passes_everything():
    assert checks.run_all([workload(), DEFAULT_DENY, ALLOW_API]) == []


# ------------------------------------------------------------------ resources
def test_missing_requests_and_memory_limit_are_reported_together():
    c = container(resources={"limits": {"cpu": "1"}})
    [v] = checks.check_resources([workload(containers=[c])])
    assert "requests.cpu" in v.message
    assert "requests.memory" in v.message
    assert "limits.memory" in v.message


def test_cpu_limit_is_optional():
    c = container(resources={"requests": {"cpu": "1m", "memory": "1Mi"}, "limits": {"memory": "1Mi"}})
    assert checks.check_resources([workload(containers=[c])]) == []


def test_init_containers_need_resources_too():
    violations = checks.check_resources([workload(init=[container(name="init", resources=None)])])
    assert len(violations) == 1
    assert "initContainer 'init'" in violations[0].resource


def test_cronjob_containers_are_found():
    assert checks.check_resources([workload("CronJob", containers=[container(resources=None)])])


def test_non_workloads_are_ignored():
    svc = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "s"}, "spec": {}}
    assert checks.check_resources([svc]) == []


# ------------------------------------------------------------------ probes
@pytest.mark.parametrize("missing", ["readinessProbe", "livenessProbe"])
def test_long_running_containers_need_both_probes(missing):
    [v] = checks.check_probes([workload("StatefulSet", containers=[container(**{missing: None})])])
    assert missing in v.message


def test_jobs_and_init_containers_are_exempt_from_probes():
    no_probes = container(readinessProbe=None, livenessProbe=None)
    assert checks.check_probes([workload("Job", containers=[no_probes])]) == []
    assert checks.check_probes([workload(init=[no_probes])]) == []


# ------------------------------------------------------------------ security
def test_pod_level_run_as_non_root_is_inherited():
    c = container(securityContext={"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}})
    pod = workload(containers=[c], pod_extra={"securityContext": {"runAsNonRoot": True}})
    assert checks.check_security_context([pod]) == []


def test_container_can_override_pod_run_as_non_root():
    c = container()
    c["securityContext"]["runAsNonRoot"] = False
    pod = workload(containers=[c], pod_extra={"securityContext": {"runAsNonRoot": True}})
    assert any("runAsNonRoot" in v.message for v in checks.check_security_context([pod]))


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        ({"runAsUser": 0}, "runAsUser must not be 0"),
        ({"privileged": True}, "privileged"),
        ({"allowPrivilegeEscalation": True}, "allowPrivilegeEscalation"),
        ({"capabilities": {"drop": ["NET_RAW"]}}, "drop must include ALL"),
        ({"capabilities": {"drop": ["ALL"], "add": ["NET_ADMIN"]}}, "adding capabilities"),
    ],
)
def test_insecure_settings_are_reported(patch, expected):
    c = container()
    c["securityContext"].update(patch)
    messages = [v.message for v in checks.check_security_context([workload(containers=[c])])]
    assert any(expected in m for m in messages), messages


def test_lowercase_all_capability_is_accepted():
    c = container()
    c["securityContext"]["capabilities"] = {"drop": ["all"]}
    assert checks.check_security_context([workload(containers=[c])]) == []


def test_missing_security_context_reports_every_rule():
    violations = checks.check_security_context([workload(containers=[container(securityContext=None)])])
    assert len(violations) == 3  # runAsNonRoot, allowPrivilegeEscalation, drop ALL


def test_host_namespaces_are_rejected():
    pod = workload(pod_extra={"hostNetwork": True})
    assert any("host namespaces" in v.message for v in checks.check_security_context([pod]))


# ------------------------------------------------------------------ images
@pytest.mark.parametrize(
    ("image", "tag"),
    [
        ("nginx", None),
        ("nginx:1.27", "1.27"),
        ("registry:5000/team/app", None),
        ("registry:5000/team/app:2.0", "2.0"),
        ("ghcr.io/a/b@sha256:" + "a" * 64, None),
    ],
)
def test_image_tag_parsing(image, tag):
    assert checks.image_tag(image) == tag


@pytest.mark.parametrize(
    ("image", "ok"),
    [
        ("app:1.0.0", True),
        ("app:dev", True),
        ("app@sha256:" + "0" * 64, True),
        ("app:latest", False),
        ("app", False),
        ("registry:5000/app", False),
        ("", False),
    ],
)
def test_image_pinning(image, ok):
    violations = checks.check_image_tags([workload(containers=[container(image=image or None)])])
    assert (violations == []) is ok


# ------------------------------------------------------------------ network policies
def test_no_default_deny_is_a_single_violation():
    [v] = checks.check_network_policies([workload(), ALLOW_API])
    assert "no default-deny" in v.message


def test_workload_outside_default_deny_is_reported():
    stray = workload(labels={"app": "other"})
    violations = checks.check_network_policies([stray, DEFAULT_DENY, ALLOW_API])
    assert {v.message for v in violations} == {
        "not covered by a default-deny policy",
        "no allow policy selects this workload",
    }


def test_workload_with_only_default_deny_is_cut_off():
    violations = checks.check_network_policies([workload(), DEFAULT_DENY])
    assert [v.message for v in violations] == ["no allow policy selects this workload"]


def test_ingress_only_policy_is_not_a_default_deny():
    ingress_only = netpol("deny-in", {}, types=("Ingress",))
    violations = checks.check_network_policies([workload(), ingress_only, ALLOW_API])
    assert "no default-deny" in violations[0].message


def test_match_expressions_are_treated_as_not_matching():
    np = DEFAULT_DENY | {"spec": DEFAULT_DENY["spec"] | {"podSelector": {"matchExpressions": [{}]}}}
    violations = checks.check_network_policies([workload(), np, ALLOW_API])
    assert [v.message for v in violations] == ["not covered by a default-deny policy"]


def test_empty_pod_selector_selects_everything():
    deny_all = netpol("deny-all", {})
    assert checks.check_network_policies([workload(labels=LABELS), deny_all, ALLOW_API]) == []


# ------------------------------------------------------------------ secrets
@pytest.mark.parametrize(
    "name", ["JWT_SECRET", "POSTGRES_PASSWORD", "DATABASE_URL", "API_KEY", "DATA_SOURCE_PASS"]
)
def test_sensitive_env_literals_are_rejected(name):
    c = container(env=[{"name": name, "value": "hunter2"}])
    [v] = checks.check_no_hardcoded_secrets([workload(containers=[c])])
    assert "secretKeyRef" in v.message


@pytest.mark.parametrize("name", ["PASSWORD_ITERATIONS", "TOKEN_MINUTES", "POSTGRES_USER"])
def test_non_secret_env_names_are_allowed(name):
    c = container(env=[{"name": name, "value": "480"}])
    assert checks.check_no_hardcoded_secrets([workload(containers=[c])]) == []


def test_secret_refs_and_empty_values_are_fine():
    c = container(
        env=[
            {"name": "JWT_SECRET", "valueFrom": {"secretKeyRef": {"name": "s", "key": "JWT_SECRET"}}},
            {"name": "API_TOKEN", "value": ""},
        ]
    )
    assert checks.check_no_hardcoded_secrets([workload(containers=[c])]) == []


def test_credentials_in_any_url_are_rejected():
    c = container(env=[{"name": "UPSTREAM", "value": "postgresql://dvir:s3cret@db:5432/dvir"}])
    [v] = checks.check_no_hardcoded_secrets([workload(containers=[c])])
    assert "embeds credentials" in v.message


def test_url_without_credentials_is_fine():
    c = container(env=[{"name": "DATA_SOURCE_URI", "value": "127.0.0.1:5432/dvir?sslmode=disable"}])
    assert checks.check_no_hardcoded_secrets([workload(containers=[c])]) == []


def test_secret_objects_with_data_need_an_explicit_allowance():
    secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "gen"}, "data": {"K": "dg=="}}
    assert len(checks.check_no_hardcoded_secrets([secret])) == 1
    assert checks.check_no_hardcoded_secrets([secret], allowed_secrets=["gen"]) == []
    empty = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "e"}}
    assert checks.check_no_hardcoded_secrets([empty]) == []


def test_configmaps_must_not_hold_secrets():
    cm = {
        "kind": "ConfigMap",
        "metadata": {"name": "c"},
        "data": {"JWT_SECRET": "x", "PASSWORD_ITERATIONS": "1"},
    }
    [v] = checks.check_no_hardcoded_secrets([cm])
    assert "JWT_SECRET" in v.message
    cm2 = {"kind": "ConfigMap", "metadata": {"name": "c"}, "data": {"conf": "url=https://u:p@host/"}}
    assert len(checks.check_no_hardcoded_secrets([cm2])) == 1


def test_find_secret_values_in_helm_values():
    values = {
        "secrets": {"existingSecret": "name-only", "jwtSecret": "", "postgresPassword": "oops"},
        "ingress": {"tls": {"secretName": "tls-cert"}},
        "extraEnv": [{"name": "X", "value": "postgres://a:b@h/db"}],
        "api": {"token": "abc", "replicas": 2},
    }
    assert sorted(checks.find_secret_values(values)) == [
        "api.token",
        "extraEnv[0].value",
        "secrets.postgresPassword",
    ]


def test_violation_str_is_readable():
    v = checks.Violation("probes", "Deployment/api", "missing livenessProbe")
    assert str(v) == "[probes] Deployment/api: missing livenessProbe"
