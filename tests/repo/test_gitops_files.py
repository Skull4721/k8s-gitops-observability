"""Validate the committed Argo CD manifests without a cluster."""

from __future__ import annotations

from pathlib import Path

import pytest

from k8spolicy import gitops
from tests.conftest import REPO, load_yaml

GITOPS = REPO / "gitops"
REPO_URL = "https://github.com/Skull4721/k8s-gitops-observability.git"
ALL_FILES = sorted(GITOPS.rglob("*.yaml"))


def docs_of_kind(kind: str) -> dict[str, dict]:
    out = {}
    for path in ALL_FILES:
        doc = load_yaml(path)
        if doc.get("kind") == kind:
            out[doc["metadata"]["name"]] = doc
    return out


APPS = docs_of_kind("Application")
PROJECTS = docs_of_kind("AppProject")


def test_every_file_parses_to_one_argo_object():
    assert ALL_FILES
    for path in ALL_FILES:
        doc = load_yaml(path)
        assert doc["apiVersion"] == "argoproj.io/v1alpha1", path
        assert doc["kind"] in {"Application", "AppProject"}, path


def test_expected_apps_exist():
    assert set(APPS) == {"root", "monitoring", "monitoring-config", "fleet-dvir-dev", "fleet-dvir-prod"}
    assert set(PROJECTS) == {"platform", "fleet-dvir"}


@pytest.mark.parametrize("name", sorted(APPS))
def test_application_is_valid(name):
    assert gitops.validate_application(APPS[name]) == []


@pytest.mark.parametrize("name", sorted(PROJECTS))
def test_project_is_valid(name):
    assert gitops.validate_project(PROJECTS[name]) == []


def test_dev_syncs_automatically_with_self_heal_and_prune():
    automated = APPS["fleet-dvir-dev"]["spec"]["syncPolicy"]["automated"]
    assert automated == {"prune": True, "selfHeal": True}


def test_prod_is_manual_and_cannot_be_deleted_by_accident():
    prod = APPS["fleet-dvir-prod"]
    assert gitops.sync_mode(prod) == "manual"
    assert "resources-finalizer.argocd.argoproj.io" not in prod["metadata"].get("finalizers", [])


def test_root_app_points_at_the_apps_directory():
    src = APPS["root"]["spec"]["source"]
    assert (REPO / src["path"]).is_dir()
    assert src["path"] == "gitops/apps"
    # the root app and its project are bootstrapped by hand, not by itself
    assert not list((REPO / src["path"]).glob("root*.yaml"))


def test_every_git_source_uses_this_repo_and_existing_paths():
    for name, app in APPS.items():
        for src in gitops.sources(app):
            if src.get("chart"):
                continue
            assert src["repoURL"] == REPO_URL, name
            if "path" in src:
                assert (REPO / src["path"]).exists(), f"{name}: {src['path']} missing"


def test_helm_value_files_exist():
    for name, app in APPS.items():
        for src in gitops.sources(app):
            for vf in (src.get("helm") or {}).get("valueFiles", []):
                if vf.startswith("$values/"):
                    path = REPO / vf.removeprefix("$values/")
                else:
                    path = REPO / src["path"] / vf
                assert path.is_file(), f"{name}: {vf}"


def test_apps_use_projects_that_allow_their_destination():
    for name, app in APPS.items():
        project = PROJECTS[app["spec"]["project"]]
        allowed = {d["namespace"] for d in project["spec"]["destinations"]}
        assert app["spec"]["destination"]["namespace"] in allowed, name
        for src in gitops.sources(app):
            assert src["repoURL"] in project["spec"]["sourceRepos"], name


def test_kube_prometheus_stack_version_matches_makefile():
    version = next(s["targetRevision"] for s in gitops.sources(APPS["monitoring"]) if s.get("chart"))
    makefile = (REPO / "Makefile").read_text()
    assert f"KPS_VERSION   ?= {version}" in makefile


def test_sync_waves_order_platform_before_apps():
    def wave(name: str) -> int:
        return int(APPS[name]["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"))

    assert wave("monitoring") < wave("monitoring-config") < wave("fleet-dvir-dev")


def test_application_files_are_named_after_their_app():
    for path in (GITOPS / "apps").glob("*.yaml"):
        doc = load_yaml(path)
        if doc["kind"] == "Application":
            assert Path(path).stem == doc["metadata"]["name"]
