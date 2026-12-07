"""Policy tests over `helm template` output. Skipped (with a reason) when the
helm CLI isn't installed; CI always installs it."""

from __future__ import annotations

import base64

import pytest

from k8spolicy import checks
from tests.conftest import CHART, needs_helm, render, render_error

pytestmark = [needs_helm, pytest.mark.helm]

DEV = ("-f", str(CHART / "values-dev.yaml"))
PROD = ("-f", str(CHART / "values-prod.yaml"))


def by_kind(docs, kind):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == kind}


@pytest.fixture(scope="module")
def dev():
    return render(*DEV)


@pytest.fixture(scope="module")
def prod():
    return render(*PROD, namespace="fleet-dvir-prod")


@pytest.fixture(scope="module")
def default():
    return render()


# ------------------------------------------------------------------ policies
@pytest.mark.parametrize("env", ["dev", "prod"])
def test_rendered_environment_passes_all_policies(env, request):
    docs = request.getfixturevalue(env)
    violations = checks.run_all(docs)
    assert violations == [], "\n".join(map(str, violations))


def test_default_values_pass_with_only_the_generated_secret(default):
    assert checks.run_all(default, allowed_secrets=["fleet-dvir-secrets"]) == []
    secret = by_kind(default, "Secret")["fleet-dvir-secrets"]
    data = {k: base64.b64decode(v).decode() for k, v in secret["data"].items()}
    assert set(data) == {"JWT_SECRET", "POSTGRES_PASSWORD", "DATABASE_URL"}
    assert len(data["JWT_SECRET"]) >= 32
    assert data["DATABASE_URL"] == (
        f"postgresql+psycopg://dvir:{data['POSTGRES_PASSWORD']}@fleet-dvir-postgresql:5432/dvir"
    )
    assert secret["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_no_secret_objects_rendered_when_using_existing_secret(env, request):
    assert by_kind(request.getfixturevalue(env), "Secret") == {}


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_network_policies_exist_with_default_deny(env, request):
    nps = by_kind(request.getfixturevalue(env), "NetworkPolicy")
    assert "fleet-dvir-default-deny" in nps
    assert {"fleet-dvir-web", "fleet-dvir-api", "fleet-dvir-migrations"} <= set(nps)


# ------------------------------------------------------------------ migrations
def test_dev_migrations_run_after_the_in_cluster_db(dev):
    job = by_kind(dev, "Job")["fleet-dvir-migrate"]
    ann = job["metadata"]["annotations"]
    assert ann["helm.sh/hook"] == "post-install,pre-upgrade"
    assert ann["argocd.argoproj.io/hook"] == "Sync"
    assert ann["argocd.argoproj.io/sync-wave"] == "1"
    sts = by_kind(dev, "StatefulSet")["fleet-dvir-postgresql"]
    assert sts["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "0"
    api = by_kind(dev, "Deployment")["fleet-dvir-api"]
    assert api["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "2"


def test_prod_migrations_are_a_pre_install_pre_upgrade_hook(prod):
    job = by_kind(prod, "Job")["fleet-dvir-migrate"]
    ann = job["metadata"]["annotations"]
    assert ann["helm.sh/hook"] == "pre-install,pre-upgrade"
    assert "argocd.argoproj.io/hook" not in ann  # Argo maps the helm hook to PreSync
    pod = job["spec"]["template"]["spec"]
    assert "serviceAccountName" not in pod  # SA doesn't exist yet at pre-install
    assert pod["containers"][0]["command"] == ["alembic", "upgrade", "head"]
    assert pod["initContainers"][0]["name"] == "wait-for-db"


def test_api_container_does_not_run_migrations(dev):
    api = by_kind(dev, "Deployment")["fleet-dvir-api"]
    command = api["spec"]["template"]["spec"]["containers"][0]["command"]
    assert command[0] == "uvicorn"
    assert "alembic" not in " ".join(command)


def test_hook_events_can_be_overridden(dev):
    docs = render(*DEV, "--set", "migrations.hookEvents=pre-upgrade")
    ann = by_kind(docs, "Job")["fleet-dvir-migrate"]["metadata"]["annotations"]
    assert ann["helm.sh/hook"] == "pre-upgrade"
    assert "argocd.argoproj.io/hook" not in ann


# ------------------------------------------------------------------ workloads
def test_hpa_owns_api_replicas(dev):
    api = by_kind(dev, "Deployment")["fleet-dvir-api"]
    assert "replicas" not in api["spec"]
    hpa = by_kind(dev, "HorizontalPodAutoscaler")["fleet-dvir-api"]
    assert hpa["spec"]["scaleTargetRef"]["name"] == "fleet-dvir-api"
    docs = render(*DEV, "--set", "api.autoscaling.enabled=false", "--set", "api.replicaCount=3")
    assert by_kind(docs, "Deployment")["fleet-dvir-api"]["spec"]["replicas"] == 3
    assert by_kind(docs, "HorizontalPodAutoscaler") == {}


def test_pdbs_cover_api_and_web(prod):
    pdbs = by_kind(prod, "PodDisruptionBudget")
    assert set(pdbs) == {"fleet-dvir-api", "fleet-dvir-web"}


def test_numeric_users_match_the_images(dev):
    users = {}
    for doc in dev:
        if doc["kind"] in ("Deployment", "StatefulSet", "Job"):
            for c in doc["spec"]["template"]["spec"]["containers"]:
                users[c["name"]] = c["securityContext"]["runAsUser"]
    assert users == {"api": 10001, "web": 101, "postgresql": 70, "postgres-exporter": 65534, "migrate": 10001}


def test_read_only_root_filesystem_everywhere(dev):
    for doc in dev:
        if doc["kind"] in ("Deployment", "StatefulSet", "Job"):
            for c in doc["spec"]["template"]["spec"]["containers"]:
                assert c["securityContext"]["readOnlyRootFilesystem"] is True, c["name"]


def test_service_account_tokens_are_not_mounted(dev):
    for doc in dev:
        if doc["kind"] in ("Deployment", "StatefulSet", "Job"):
            assert doc["spec"]["template"]["spec"]["automountServiceAccountToken"] is False


def test_web_proxies_api_inside_the_namespace(prod):
    conf = by_kind(prod, "ConfigMap")["fleet-dvir-web-nginx"]["data"]["nginx.conf"]
    assert "server fleet-dvir-api.fleet-dvir-prod.svc.cluster.local:8000;" in conf
    assert "listen 8080;" in conf
    assert "location = /api/metrics" in conf


# ------------------------------------------------------------------ database
def test_prod_has_no_in_cluster_database(prod):
    assert by_kind(prod, "StatefulSet") == {}
    assert "fleet-dvir-postgresql" not in by_kind(prod, "NetworkPolicy")
    api_np = by_kind(prod, "NetworkPolicy")["fleet-dvir-api"]
    egress_cidrs = [t.get("ipBlock", {}).get("cidr") for rule in api_np["spec"]["egress"] for t in rule["to"]]
    assert "10.20.0.0/24" in egress_cidrs


def test_dev_database_has_pvc_and_exporter(dev):
    sts = by_kind(dev, "StatefulSet")["fleet-dvir-postgresql"]
    claim = sts["spec"]["volumeClaimTemplates"][0]
    assert claim["spec"]["resources"]["requests"]["storage"] == "1Gi"
    names = [c["name"] for c in sts["spec"]["template"]["spec"]["containers"]]
    assert names == ["postgresql", "postgres-exporter"]


def test_database_accepts_only_api_and_migrations(dev):
    np = by_kind(dev, "NetworkPolicy")["fleet-dvir-postgresql"]
    peers = [
        p["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
        for p in np["spec"]["ingress"][0]["from"]
    ]
    assert peers == ["api", "migrations"]
    assert np["spec"]["egress"] == []


# ------------------------------------------------------------------ metrics toggle
def test_metrics_toggle(dev):
    svc = by_kind(dev, "Service")["fleet-dvir-api"]
    assert "fleet-dvir.io/metrics" not in svc["metadata"]["labels"]
    api_np = by_kind(dev, "NetworkPolicy")["fleet-dvir-api"]
    assert len(api_np["spec"]["ingress"][0]["from"]) == 1  # web only

    on = render(*DEV, "--set", "metrics.api.enabled=true")
    assert (
        by_kind(on, "Service")["fleet-dvir-api"]["metadata"]["labels"]["fleet-dvir.io/metrics"] == "enabled"
    )
    peers = by_kind(on, "NetworkPolicy")["fleet-dvir-api"]["spec"]["ingress"][0]["from"]
    assert {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}}} in peers


# ------------------------------------------------------------------ ingress
def test_ingress_with_tls(prod):
    ing = by_kind(prod, "Ingress")["fleet-dvir"]
    assert ing["spec"]["tls"][0]["secretName"] == "fleet-dvir-tls"
    backend = ing["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
    assert backend["name"] == "fleet-dvir-web"


# ------------------------------------------------------------------ guard rails
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--set", "api.image.tag=latest"), "tag"),  # schema or template guard
        (("--set", "postgresql.enabled=false"), "existingSecret"),
        (
            ("--set", "postgresql.enabled=false", "--set", "secrets.existingSecret=s"),
            "externalDatabase.cidr",
        ),
        (("--set", "ingress.enabled=true", "--set", "ingress.tls.enabled=true"), "secretName"),
        (("--set", "secrets.jwtSecret=short"), "32 characters"),
    ],
)
def test_bad_configurations_fail_to_render(args, message):
    assert message in render_error(*args)
