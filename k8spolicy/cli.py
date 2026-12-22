"""Command line entry point used by the Makefile and CI.

python -m k8spolicy check rendered.yaml [--allow-secret NAME]
python -m k8spolicy extract-rules monitoring/prometheus-rules.yaml build/rules.yaml
python -m k8spolicy dashboard-rules monitoring/dashboards/fleet-dvir.json build/dash.yaml
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from . import checks, monitoring
from .manifests import load_all


def _check(args: argparse.Namespace) -> int:
    docs = []
    for path in args.files:
        docs.extend(load_all(Path(path).read_text(encoding="utf-8")))
    violations = checks.run_all(docs, allowed_secrets=args.allow_secret)
    for v in violations:
        print(v)
    print(f"{len(docs)} objects checked, {len(violations)} violation(s)")
    return 1 if violations else 0


def _extract_rules(args: argparse.Namespace) -> int:
    doc = yaml.safe_load(Path(args.source).read_text(encoding="utf-8"))
    errors = monitoring.validate_prometheus_rule(doc)
    for e in errors:
        print(e, file=sys.stderr)
    if errors:
        return 1
    _write_yaml(args.dest, monitoring.to_rule_file(doc))
    return 0


def _dashboard_rules(args: argparse.Namespace) -> int:
    dashboard = json.loads(Path(args.source).read_text(encoding="utf-8"))
    problems = monitoring.dashboard_problems(dashboard)
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        return 1
    queries = monitoring.dashboard_queries(dashboard, {"namespace": "fleet-dvir-dev", "datasource": "prom"})
    _write_yaml(args.dest, monitoring.queries_rule_file(queries))
    print(f"{len(queries)} dashboard queries written to {args.dest}")
    return 0


def _write_yaml(dest: str, data: object) -> None:
    out = Path(dest)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k8spolicy")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="run workload policies over rendered manifests")
    p.add_argument("files", nargs="+")
    p.add_argument("--allow-secret", action="append", default=[], help="Secret name allowed to carry data")
    p.set_defaults(func=_check)

    p = sub.add_parser("extract-rules", help="PrometheusRule -> plain rule file for promtool")
    p.add_argument("source")
    p.add_argument("dest")
    p.set_defaults(func=_extract_rules)

    p = sub.add_parser("dashboard-rules", help="dashboard queries -> rule file for promtool syntax checks")
    p.add_argument("source")
    p.add_argument("dest")
    p.set_defaults(func=_dashboard_rules)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, yaml.YAMLError, ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
        # YAML diagnostics can contain a full line of secret material.
        print(f"Cannot process input ({type(exc).__name__})", file=sys.stderr)
        return 2
