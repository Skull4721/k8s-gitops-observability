"""Checks and conversions for PrometheusRule objects and Grafana dashboards."""

from __future__ import annotations

import re
from typing import Any

SEVERITIES = frozenset({"critical", "warning", "info"})
REQUIRED_ANNOTATIONS = ("summary", "description", "runbook_url")
_DURATION = re.compile(r"^([0-9]+(ms|s|m|h|d|w|y))+$")


# ------------------------------------------------------------------ alert rules
def iter_rules(prometheus_rule: dict[str, Any]):
    for group in (prometheus_rule.get("spec") or {}).get("groups") or []:
        for rule in group.get("rules") or []:
            yield group.get("name"), rule


def alert_names(prometheus_rule: dict[str, Any]) -> list[str]:
    return [r["alert"] for _, r in iter_rules(prometheus_rule) if "alert" in r]


def validate_prometheus_rule(doc: dict[str, Any]) -> list[str]:
    """Structural checks promtool doesn't do: our labelling and runbook conventions."""
    errors: list[str] = []
    if doc.get("apiVersion") != "monitoring.coreos.com/v1" or doc.get("kind") != "PrometheusRule":
        return ["not a monitoring.coreos.com/v1 PrometheusRule"]
    groups = (doc.get("spec") or {}).get("groups") or []
    if not groups:
        errors.append("spec.groups is empty")
    group_names = [g.get("name") for g in groups]
    if len(group_names) != len(set(group_names)):
        errors.append("duplicate group names")
    seen: set[str] = set()
    for group_name, rule in iter_rules(doc):
        name = rule.get("alert") or rule.get("record")
        where = f"{group_name}/{name}"
        if not name:
            errors.append(f"{group_name}: rule without alert or record name")
            continue
        if not str(rule.get("expr") or "").strip():
            errors.append(f"{where}: empty expr")
        if "record" in rule:
            continue
        if name in seen:
            errors.append(f"{where}: duplicate alert name")
        seen.add(name)
        if not _DURATION.match(str(rule.get("for", ""))):
            errors.append(f"{where}: needs a 'for' duration so one bad scrape doesn't page")
        severity = (rule.get("labels") or {}).get("severity")
        if severity not in SEVERITIES:
            errors.append(f"{where}: severity must be one of {sorted(SEVERITIES)}")
        annotations = rule.get("annotations") or {}
        for key in REQUIRED_ANNOTATIONS:
            if not annotations.get(key):
                errors.append(f"{where}: missing annotation {key}")
        url = str(annotations.get("runbook_url", ""))
        if url and not url.startswith("https://"):
            errors.append(f"{where}: runbook_url must be an https URL")
        elif url and "#" not in url:
            errors.append(f"{where}: runbook_url should point at a section (#anchor)")
    return errors


def to_rule_file(prometheus_rule: dict[str, Any]) -> dict[str, Any]:
    """Strip the CRD wrapper: the result is a plain Prometheus rule file for promtool."""
    return {"groups": (prometheus_rule.get("spec") or {}).get("groups") or []}


def runbook_anchor(url: str) -> str:
    return url.split("#", 1)[1] if "#" in url else ""


def github_anchor(heading: str) -> str:
    """The id GitHub gives a Markdown heading: lowercase, punctuation dropped, spaces to dashes."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def markdown_anchors(markdown: str) -> set[str]:
    anchors = set()
    in_code = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code and (m := re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)):
            anchors.add(github_anchor(m.group(1)))
    return anchors


# ------------------------------------------------------------------ dashboards
def iter_panels(dashboard: dict[str, Any]):
    """Yield every panel, including panels nested in collapsed rows."""
    for panel in dashboard.get("panels") or []:
        yield panel
        yield from panel.get("panels") or []


def dashboard_problems(dashboard: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for key in ("uid", "title", "panels", "schemaVersion"):
        if not dashboard.get(key):
            problems.append(f"missing {key}")
    if dashboard.get("id") is not None:
        problems.append("id must be null so the dashboard imports into any Grafana")
    variables = {v.get("name") for v in (dashboard.get("templating") or {}).get("list") or []}
    ids: set[int] = set()
    for panel in iter_panels(dashboard):
        title = panel.get("title") or f"panel {panel.get('id')}"
        pid = panel.get("id")
        if not isinstance(pid, int):
            problems.append(f"{title}: id must be an integer")
        elif pid in ids:
            problems.append(f"{title}: duplicate panel id {pid}")
        else:
            ids.add(pid)
        grid = panel.get("gridPos") or {}
        if not all(isinstance(grid.get(k), int) for k in ("x", "y", "w", "h")):
            problems.append(f"{title}: gridPos needs integer x, y, w, h")
        elif grid["x"] + grid["w"] > 24:
            problems.append(f"{title}: wider than the 24-column grid")
        if panel.get("type") == "row":
            continue
        targets = panel.get("targets") or []
        if not targets:
            problems.append(f"{title}: no queries")
        for t in targets:
            if not str(t.get("expr") or "").strip():
                problems.append(f"{title}: target {t.get('refId')} has no expr")
            for var in re.findall(r"\$\{?(\w+)", str(t.get("expr") or "")):
                if var not in variables and not var.startswith("__"):
                    problems.append(f"{title}: uses undefined variable ${var}")
    return problems


def dashboard_queries(
    dashboard: dict[str, Any], substitutions: dict[str, str] | None = None
) -> list[tuple[str, str]]:
    """(panel title, PromQL) pairs with template variables replaced by sample values,
    so the queries can be syntax-checked by promtool."""
    subs = {"__rate_interval": "5m", "__interval": "1m", "__range": "1h"}
    subs.update(substitutions or {})

    def replace(match: re.Match[str]) -> str:
        return subs.get(match.group(1) or match.group(2), match.group(0))

    out = []
    for panel in iter_panels(dashboard):
        for t in panel.get("targets") or []:
            expr = str(t.get("expr") or "")
            if expr:
                expr = re.sub(r"\$\{(\w+)(?::\w+)?\}|\$(\w+)", replace, expr)
                out.append((panel.get("title", ""), expr))
    return out


def queries_rule_file(queries: list[tuple[str, str]]) -> dict[str, Any]:
    """Wrap queries as recording rules: `promtool check rules` then validates the PromQL."""
    return {
        "groups": [
            {
                "name": "dashboard-query-syntax",
                "rules": [
                    {"record": f"dashboard:query_{i}:check", "expr": expr}
                    for i, (_, expr) in enumerate(queries)
                ],
            }
        ]
    }
