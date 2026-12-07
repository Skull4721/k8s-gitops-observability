from __future__ import annotations

import json

import yaml

from k8spolicy.cli import main
from tests.factories import ALLOW_API, DEFAULT_DENY, container, workload


def write_docs(path, docs):
    path.write_text(yaml.safe_dump_all(docs), encoding="utf-8")
    return str(path)


def test_check_passes_and_fails(tmp_path, capsys):
    good = write_docs(tmp_path / "good.yaml", [workload(), DEFAULT_DENY, ALLOW_API])
    assert main(["check", good]) == 0
    assert "0 violation(s)" in capsys.readouterr().out

    bad = write_docs(tmp_path / "bad.yaml", [workload(containers=[container(image="x:latest")])])
    assert main(["check", bad]) == 1
    out = capsys.readouterr().out
    assert "[image-tag]" in out
    assert "[network-policy]" in out


def test_check_allow_secret(tmp_path):
    secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "gen"}, "data": {"a": "Yg=="}}
    path = write_docs(tmp_path / "s.yaml", [secret, workload(), DEFAULT_DENY, ALLOW_API])
    assert main(["check", path]) == 1
    assert main(["check", path, "--allow-secret", "gen"]) == 0


def test_extract_rules(tmp_path, repo):
    dest = tmp_path / "out" / "rules.yaml"
    assert main(["extract-rules", str(repo / "monitoring" / "prometheus-rules.yaml"), str(dest)]) == 0
    assert "groups" in yaml.safe_load(dest.read_text())


def test_extract_rules_rejects_invalid(tmp_path, capsys):
    src = tmp_path / "bad.yaml"
    src.write_text("apiVersion: v1\nkind: ConfigMap\n")
    assert main(["extract-rules", str(src), str(tmp_path / "x.yaml")]) == 1
    assert "PrometheusRule" in capsys.readouterr().err


def test_dashboard_rules(tmp_path, repo, capsys):
    dest = tmp_path / "dash.yaml"
    assert (
        main(["dashboard-rules", str(repo / "monitoring" / "dashboards" / "fleet-dvir.json"), str(dest)]) == 0
    )
    rules = yaml.safe_load(dest.read_text())["groups"][0]["rules"]
    assert rules
    assert all("$" not in r["expr"] for r in rules)

    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"title": "x"}))
    assert main(["dashboard-rules", str(broken), str(dest)]) == 1
    assert "missing uid" in capsys.readouterr().err
