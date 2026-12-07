"""Validate alert rules, monitors and the dashboard as committed."""

from __future__ import annotations

import json
import subprocess

import pytest
import yaml

from k8spolicy import monitoring
from tests.conftest import PROMTOOL, REPO, load_yaml, needs_promtool

MON = REPO / "monitoring"
RULES = load_yaml(MON / "prometheus-rules.yaml")
DASHBOARD = json.loads((MON / "dashboards" / "fleet-dvir.json").read_text(encoding="utf-8"))
README = (REPO / "README.md").read_text(encoding="utf-8")

REQUIRED_ALERTS = {
    "FleetDvirApiDown",
    "FleetDvirApiHigh5xxRate",
    "FleetDvirApiHighLatencyP95",
    "FleetDvirPodCrashLooping",
    "FleetDvirDatabaseDown",
    "FleetDvirPvcAlmostFull",
}


def test_prometheus_rule_follows_conventions():
    assert monitoring.validate_prometheus_rule(RULES) == []


def test_all_required_alerts_exist():
    assert set(monitoring.alert_names(RULES)) == REQUIRED_ALERTS


def test_every_runbook_link_resolves_to_a_readme_heading():
    anchors = monitoring.markdown_anchors(README)
    for _, rule in monitoring.iter_rules(RULES):
        anchor = monitoring.runbook_anchor(rule["annotations"]["runbook_url"])
        assert anchor == rule["alert"].lower()
        assert anchor in anchors, f"README has no heading for {rule['alert']}"


def test_every_alert_has_a_promtool_unit_test():
    tests = load_yaml(MON / "tests" / "alerts_test.yaml")
    tested = {t["alertname"] for case in tests["tests"] for t in case.get("alert_rule_test", [])}
    assert tested == REQUIRED_ALERTS


def test_alerts_only_watch_fleet_dvir():
    for _, rule in monitoring.iter_rules(RULES):
        expr = rule["expr"]
        assert 'namespace=~"fleet-dvir-.*"' in expr or 'job="fleet-dvir-' in expr, rule["alert"]


def test_monitors_select_what_the_chart_labels():
    sm = load_yaml(MON / "servicemonitor-api.yaml")
    pm = load_yaml(MON / "podmonitor-postgres.yaml")
    assert sm["spec"]["selector"]["matchLabels"] == {
        "app.kubernetes.io/name": "fleet-dvir",
        "app.kubernetes.io/component": "api",
        "fleet-dvir.io/metrics": "enabled",
    }
    assert pm["spec"]["selector"]["matchLabels"]["app.kubernetes.io/component"] == "database"
    # the job labels the alerts rely on
    assert sm["spec"]["endpoints"][0]["relabelings"][0]["replacement"] == "fleet-dvir-api"
    assert pm["spec"]["podMetricsEndpoints"][0]["relabelings"][0]["replacement"] == "fleet-dvir-postgres"
    chart_api_service = (REPO / "charts/fleet-dvir/templates/api-service.yaml").read_text()
    assert 'fleet-dvir.io/metrics: "enabled"' in chart_api_service


def test_kustomization_lists_existing_files():
    kust = load_yaml(MON / "kustomization.yaml")
    for res in kust["resources"]:
        assert (MON / res).is_file(), res
    for gen in kust["configMapGenerator"]:
        for f in gen["files"]:
            assert (MON / f).is_file(), f
        assert gen["options"]["labels"]["grafana_dashboard"] == "1"


def test_dashboard_is_valid():
    assert monitoring.dashboard_problems(DASHBOARD) == []


def test_dashboard_covers_required_signals():
    exprs = " ".join(e for _, e in monitoring.dashboard_queries(DASHBOARD))
    for needle in [
        "http_requests_total",  # request rate
        'status="5xx"',  # errors
        "http_request_duration_highr_seconds_bucket",  # latency
        "kube_pod_container_status_restarts_total",  # pod restarts
        "pg_stat_database_numbackends",  # DB connections
    ]:
        assert needle in exprs, needle


def test_dashboard_json_matches_generator():
    import importlib.util

    spec = importlib.util.spec_from_file_location("gen_dashboard", REPO / "scripts" / "gen_dashboard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.build() == DASHBOARD, "run `python scripts/gen_dashboard.py` and commit the result"


def test_kube_prometheus_stack_values_parse_and_never_hold_a_password():
    values = load_yaml(MON / "kube-prometheus-stack-values.yaml")
    assert values["grafana"]["admin"]["existingSecret"] == "grafana-admin"
    assert "adminPassword" not in values["grafana"]
    pspec = values["prometheus"]["prometheusSpec"]
    assert pspec["serviceMonitorSelectorNilUsesHelmValues"] is False
    assert pspec["ruleSelectorNilUsesHelmValues"] is False


# ------------------------------------------------------------------ promtool
@needs_promtool
@pytest.mark.promtool
def test_promtool_checks_rules_and_dashboard_queries(tmp_path):
    rules = tmp_path / "rules.yaml"
    rules.write_text(yaml.safe_dump(monitoring.to_rule_file(RULES)))
    dash = tmp_path / "dash.yaml"
    queries = monitoring.dashboard_queries(DASHBOARD, {"namespace": "fleet-dvir-dev"})
    dash.write_text(yaml.safe_dump(monitoring.queries_rule_file(queries)))
    result = subprocess.run(
        [PROMTOOL, "check", "rules", str(rules), str(dash)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


@needs_promtool
@pytest.mark.promtool
def test_promtool_alert_unit_tests():
    build = REPO / "build"
    build.mkdir(exist_ok=True)
    (build / "prometheus-rules.yaml").write_text(yaml.safe_dump(monitoring.to_rule_file(RULES)))
    result = subprocess.run(
        [PROMTOOL, "test", "rules", str(MON / "tests" / "alerts_test.yaml")], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
