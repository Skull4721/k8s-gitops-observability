"""Generate monitoring/dashboards/fleet-dvir.json.

The JSON is committed (Grafana and the ConfigMap generator read it directly);
this script is the readable source of truth. Re-run after editing:

  python scripts/gen_dashboard.py
"""

from __future__ import annotations

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "${datasource}"}
API = 'job="fleet-dvir-api", namespace="$namespace"'
PG = 'job="fleet-dvir-postgres", namespace="$namespace", datname="dvir"'
OUT = Path(__file__).resolve().parent.parent / "monitoring" / "dashboards" / "fleet-dvir.json"

_next_id = 0


def _id() -> int:
    global _next_id
    _next_id += 1
    return _next_id


def target(expr: str, legend: str = "", ref: str = "A") -> dict:
    return {"datasource": DS, "expr": expr, "legendFormat": legend or "__auto", "refId": ref}


def row(title: str, y: int) -> dict:
    return {
        "type": "row",
        "title": title,
        "id": _id(),
        "collapsed": False,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
        "panels": [],
    }


def stat(
    title: str,
    expr: str,
    unit: str,
    x: int,
    y: int,
    thresholds: list[tuple[str, float | None]],
    description: str = "",
) -> dict:
    return {
        "type": "stat",
        "title": title,
        "id": _id(),
        "datasource": DS,
        "description": description,
        "gridPos": {"x": x, "y": y, "w": 4, "h": 4},
        "targets": [target(expr)],
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "noValue": "no data",
                "thresholds": {
                    "mode": "absolute",
                    "steps": [{"color": c, "value": v} for c, v in thresholds],
                },
            },
            "overrides": [],
        },
        "options": {
            "colorMode": "background",
            "graphMode": "area",
            "reduceOptions": {"calcs": ["lastNotNull"]},
        },
    }


def series(
    title: str,
    targets: list[dict],
    unit: str,
    x: int,
    y: int,
    w: int = 12,
    description: str = "",
    stack: bool = False,
) -> dict:
    custom = {"lineWidth": 1, "fillOpacity": 10, "showPoints": "never"}
    if stack:
        custom["stacking"] = {"mode": "normal", "group": "A"}
    return {
        "type": "timeseries",
        "title": title,
        "id": _id(),
        "datasource": DS,
        "description": description,
        "gridPos": {"x": x, "y": y, "w": w, "h": 8},
        "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "custom": custom}, "overrides": []},
        "options": {
            "legend": {"displayMode": "list", "placement": "bottom"},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    }


def build() -> dict:
    needs_patch = "Needs the API metrics patch (app-patches/0001) and metrics.api.enabled=true."
    rate = f"sum(rate(http_requests_total{{{API}}}[$__rate_interval]))"
    err = f'sum(rate(http_requests_total{{{API}, status="5xx"}}[$__rate_interval])) / {rate}'
    p = (
        "histogram_quantile({q}, sum by (le) (rate(http_request_duration_highr_seconds_bucket{{"
        + API
        + "}}[$__rate_interval])))"
    )

    panels = [
        row("Overview", 0),
        stat("Request rate", rate, "reqps", 0, 1, [("green", None)], needs_patch),
        stat(
            "5xx ratio",
            err,
            "percentunit",
            4,
            1,
            [("green", None), ("orange", 0.01), ("red", 0.05)],
            needs_patch,
        ),
        stat(
            "p95 latency",
            p.format(q=0.95),
            "s",
            8,
            1,
            [("green", None), ("orange", 0.5), ("red", 1)],
            needs_patch,
        ),
        stat(
            "API pods available",
            'sum(kube_deployment_status_replicas_available{namespace="$namespace", deployment=~".+-api"})',
            "none",
            12,
            1,
            [("red", None), ("green", 1)],
        ),
        stat(
            "Database up",
            'max(pg_up{job="fleet-dvir-postgres", namespace="$namespace"})',
            "bool_yes_no",
            16,
            1,
            [("red", None), ("green", 1)],
        ),
        stat(
            "Restarts (1h)",
            'sum(increase(kube_pod_container_status_restarts_total{namespace="$namespace"}[1h]))',
            "none",
            20,
            1,
            [("green", None), ("orange", 1), ("red", 5)],
        ),
        row("API traffic", 5),
        series(
            "Request rate by route",
            [
                target(
                    f"sum by (handler) (rate(http_requests_total{{{API}}}[$__rate_interval]))", "{{handler}}"
                )
            ],
            "reqps",
            0,
            6,
            description=needs_patch,
        ),
        series(
            "Responses by status class",
            [target(f"sum by (status) (rate(http_requests_total{{{API}}}[$__rate_interval]))", "{{status}}")],
            "reqps",
            12,
            6,
            description=needs_patch,
            stack=True,
        ),
        series(
            "Latency percentiles",
            [
                target(p.format(q=0.5), "p50", "A"),
                target(p.format(q=0.95), "p95", "B"),
                target(p.format(q=0.99), "p99", "C"),
            ],
            "s",
            0,
            14,
            description=needs_patch,
        ),
        series(
            "Error ratio (5xx)", [target(err, "5xx ratio")], "percentunit", 12, 14, description=needs_patch
        ),
        row("Pods", 22),
        series(
            "Container restarts (increase over 15m)",
            [
                target(
                    "sum by (pod) ("
                    'increase(kube_pod_container_status_restarts_total{namespace="$namespace"}[15m]))',
                    "{{pod}}",
                )
            ],
            "none",
            0,
            23,
            w=8,
        ),
        series(
            "Replicas (available vs. HPA desired)",
            [
                target(
                    'kube_deployment_status_replicas_available{namespace="$namespace"}',
                    "{{deployment}} available",
                    "A",
                ),
                target(
                    'kube_horizontalpodautoscaler_status_desired_replicas{namespace="$namespace"}',
                    "{{horizontalpodautoscaler}} desired",
                    "B",
                ),
            ],
            "none",
            8,
            23,
            w=8,
        ),
        series(
            "CPU by pod",
            [
                target(
                    "sum by (pod) (rate(container_cpu_usage_seconds_total{"
                    'namespace="$namespace", container!=""}'
                    "[$__rate_interval]))",
                    "{{pod}}",
                )
            ],
            "cores",
            16,
            23,
            w=8,
        ),
        row("Database", 31),
        series(
            "DB connections",
            [
                target(
                    f"sum(pg_stat_database_numbackends{{{PG}}})",
                    "open connections",
                    "A",
                ),
                target(
                    'max(pg_settings_max_connections{job="fleet-dvir-postgres", namespace="$namespace"})',
                    "max_connections",
                    "B",
                ),
            ],
            "none",
            0,
            32,
            w=8,
        ),
        series(
            "Connections by state",
            [
                target(
                    f"sum by (state) (pg_stat_activity_count{{{PG}}})",
                    "{{state}}",
                )
            ],
            "none",
            8,
            32,
            w=8,
            stack=True,
        ),
        series(
            "Volume usage",
            [
                target(
                    '1 - (kubelet_volume_stats_available_bytes{namespace="$namespace"}'
                    ' / kubelet_volume_stats_capacity_bytes{namespace="$namespace"})',
                    "{{persistentvolumeclaim}}",
                )
            ],
            "percentunit",
            16,
            32,
            w=8,
        ),
    ]
    return {
        "id": None,
        "uid": "fleet-dvir-overview",
        "title": "Fleet DVIR / Overview",
        "description": "Traffic, errors, latency, pod health and database for fleet-dvir.",
        "tags": ["fleet-dvir", "kubernetes"],
        "timezone": "browser",
        "editable": True,
        "graphTooltip": 1,
        "refresh": "30s",
        "schemaVersion": 39,
        "version": 1,
        "time": {"from": "now-3h", "to": "now"},
        "templating": {
            "list": [
                {
                    "name": "datasource",
                    "type": "datasource",
                    "query": "prometheus",
                    "label": "Data source",
                    "current": {},
                    "hide": 0,
                },
                {
                    "name": "namespace",
                    "type": "query",
                    "label": "Namespace",
                    "datasource": DS,
                    "query": {
                        "query": 'label_values(kube_pod_info{namespace=~"fleet-dvir-.*"}, namespace)',
                        "refId": "namespace",
                    },
                    "definition": 'label_values(kube_pod_info{namespace=~"fleet-dvir-.*"}, namespace)',
                    "refresh": 2,
                    "current": {},
                    "hide": 0,
                    "includeAll": False,
                    "multi": False,
                    "sort": 1,
                },
            ]
        },
        "annotations": {"list": []},
        "links": [
            {
                "title": "Runbooks",
                "type": "link",
                "targetBlank": True,
                "url": "https://github.com/Skull4721/k8s-gitops-observability#alerts-and-runbooks",
            }
        ],
        "panels": panels,
    }


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")
