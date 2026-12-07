from __future__ import annotations

import copy

import pytest

from k8spolicy import monitoring

RULE = {
    "alert": "Down",
    "expr": "up == 0",
    "for": "2m",
    "labels": {"severity": "critical"},
    "annotations": {"summary": "s", "description": "d", "runbook_url": "https://x/README.md#down"},
}


def prom_rule(*rules, groups=None):
    return {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "PrometheusRule",
        "metadata": {"name": "r"},
        "spec": {"groups": groups if groups is not None else [{"name": "g", "rules": list(rules)}]},
    }


def with_changes(**changes):
    r = copy.deepcopy(RULE)
    for k, v in changes.items():
        if v is None:
            r.pop(k)
        else:
            r[k] = v
    return r


def test_valid_rule_passes():
    assert monitoring.validate_prometheus_rule(prom_rule(RULE)) == []
    assert monitoring.alert_names(prom_rule(RULE)) == ["Down"]


def test_wrong_kind_is_rejected_early():
    assert monitoring.validate_prometheus_rule({"kind": "ConfigMap"}) == [
        "not a monitoring.coreos.com/v1 PrometheusRule"
    ]


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"for": None}, "'for' duration"),
        ({"for": "soon"}, "'for' duration"),
        ({"expr": "  "}, "empty expr"),
        ({"labels": {"severity": "page"}}, "severity"),
        ({"annotations": {"summary": "s", "description": "d"}}, "runbook_url"),
        ({"annotations": {**RULE["annotations"], "runbook_url": "http://x#a"}}, "https"),
        ({"annotations": {**RULE["annotations"], "runbook_url": "https://x/runbook"}}, "#anchor"),
    ],
)
def test_rule_problems(changes, fragment):
    errors = monitoring.validate_prometheus_rule(prom_rule(with_changes(**changes)))
    assert any(fragment in e for e in errors), errors


def test_duplicates_and_empty_groups():
    errors = monitoring.validate_prometheus_rule(prom_rule(RULE, RULE))
    assert any("duplicate alert" in e for e in errors)
    errors = monitoring.validate_prometheus_rule(
        prom_rule(groups=[{"name": "g", "rules": []}, {"name": "g", "rules": []}])
    )
    assert "duplicate group names" in errors
    assert "spec.groups is empty" in monitoring.validate_prometheus_rule(prom_rule(groups=[]))


def test_recording_rules_skip_alert_conventions_and_nameless_rules_fail():
    record = {"record": "job:up:sum", "expr": "sum(up)"}
    assert monitoring.validate_prometheus_rule(prom_rule(record)) == []
    errors = monitoring.validate_prometheus_rule(prom_rule({"expr": "up"}))
    assert errors == ["g: rule without alert or record name"]


def test_to_rule_file_strips_crd_wrapper():
    assert monitoring.to_rule_file(prom_rule(RULE)) == {"groups": [{"name": "g", "rules": [RULE]}]}


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("FleetDvirApiDown", "fleetdvirapidown"),
        ("How a deploy works", "how-a-deploy-works"),
        ("Alerts and runbooks", "alerts-and-runbooks"),
        ("Trade-offs (and why)", "trade-offs-and-why"),
    ],
)
def test_github_anchor(heading, anchor):
    assert monitoring.github_anchor(heading) == anchor


def test_markdown_anchors_ignore_code_blocks():
    md = "# Title\n```bash\n# not a heading\n```\n### FleetDvirApiDown\n"
    assert monitoring.markdown_anchors(md) == {"title", "fleetdvirapidown"}


def test_runbook_anchor():
    assert monitoring.runbook_anchor("https://x/README.md#abc") == "abc"
    assert monitoring.runbook_anchor("https://x/README.md") == ""


# ------------------------------------------------------------------ dashboards
def dashboard(**extra):
    d = {
        "uid": "u",
        "title": "t",
        "schemaVersion": 39,
        "id": None,
        "templating": {"list": [{"name": "namespace"}, {"name": "datasource"}]},
        "panels": [
            {"type": "row", "id": 1, "title": "row", "gridPos": {"x": 0, "y": 0, "w": 24, "h": 1}},
            {
                "type": "timeseries",
                "id": 2,
                "title": "rate",
                "gridPos": {"x": 0, "y": 1, "w": 12, "h": 8},
                "targets": [{"refId": "A", "expr": 'rate(x{ns="$namespace"}[$__rate_interval])'}],
            },
        ],
    }
    d.update(extra)
    return d


def test_valid_dashboard_has_no_problems():
    assert monitoring.dashboard_problems(dashboard()) == []


def test_dashboard_problems_are_specific():
    d = dashboard(id=7, uid="")
    d["panels"].append(
        {"type": "stat", "id": 2, "title": "dup", "gridPos": {"x": 20, "y": 0, "w": 8, "h": 4}}
    )
    d["panels"].append(
        {
            "type": "stat",
            "id": "x",
            "title": "bad",
            "gridPos": {"x": 0},
            "targets": [{"refId": "A", "expr": ""}],
        }
    )
    d["panels"].append(
        {
            "type": "stat",
            "id": 9,
            "title": "var",
            "gridPos": {"x": 0, "y": 0, "w": 1, "h": 1},
            "targets": [{"refId": "A", "expr": 'up{x="$cluster"}'}],
        }
    )
    problems = monitoring.dashboard_problems(d)
    for fragment in [
        "missing uid",
        "id must be null",
        "duplicate panel id 2",
        "wider than the 24-column grid",
        "dup: no queries",
        "bad: id must be an integer",
        "bad: gridPos needs integer",
        "bad: target A has no expr",
        "undefined variable $cluster",
    ]:
        assert any(fragment in p for p in problems), (fragment, problems)


def test_nested_row_panels_are_checked():
    d = dashboard()
    d["panels"][0]["panels"] = [
        {"type": "stat", "id": 1, "title": "inner", "gridPos": {"x": 0, "y": 0, "w": 1, "h": 1}}
    ]
    problems = monitoring.dashboard_problems(d)
    assert any("duplicate panel id 1" in p for p in problems)


def test_dashboard_queries_substitute_variables():
    d = dashboard()
    d["panels"][1]["targets"].append({"refId": "B", "expr": 'up{ns="${namespace}", x="${namespace:regex}"}'})
    d["panels"][1]["targets"].append({"refId": "C", "expr": ""})
    queries = monitoring.dashboard_queries(d, {"namespace": "dev"})
    assert queries == [
        ("rate", 'rate(x{ns="dev"}[5m])'),
        ("rate", 'up{ns="dev", x="dev"}'),
    ]


def test_unknown_variables_are_left_alone():
    d = dashboard()
    d["panels"][1]["targets"][0]["expr"] = 'up{a="$unknown"}'
    assert monitoring.dashboard_queries(d) == [("rate", 'up{a="$unknown"}')]


def test_queries_rule_file_names_are_valid_metric_names():
    rf = monitoring.queries_rule_file([("a", "up"), ("b", "sum(up)")])
    names = [r["record"] for r in rf["groups"][0]["rules"]]
    assert names == ["dashboard:query_0:check", "dashboard:query_1:check"]
