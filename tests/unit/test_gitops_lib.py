from __future__ import annotations

import copy

import pytest

from k8spolicy import gitops

APP = {
    "apiVersion": "argoproj.io/v1alpha1",
    "kind": "Application",
    "metadata": {"name": "a", "namespace": "argocd"},
    "spec": {
        "project": "team",
        "source": {"repoURL": "https://git/x.git", "targetRevision": "main", "path": "charts/x"},
        "destination": {"server": "https://kubernetes.default.svc", "namespace": "x"},
        "syncPolicy": {"automated": {"prune": True, "selfHeal": True}},
    },
}


def app(**spec_changes):
    a = copy.deepcopy(APP)
    for k, v in spec_changes.items():
        if v is None:
            a["spec"].pop(k, None)
        else:
            a["spec"][k] = v
    return a


def test_valid_app():
    assert gitops.validate_application(APP) == []
    assert gitops.sync_mode(APP) == "automated"
    assert gitops.sync_mode(app(syncPolicy={"syncOptions": []})) == "manual"
    assert gitops.sync_mode(app(syncPolicy=None)) == "manual"


def test_multi_source_app():
    a = app(
        source=None,
        sources=[
            {"repoURL": "https://charts", "chart": "kps", "targetRevision": "65.1.1"},
            {"repoURL": "https://git/x.git", "targetRevision": "main", "ref": "values"},
        ],
    )
    assert gitops.validate_application(a) == []
    assert len(gitops.sources(a)) == 2


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"project": "default"}, "AppProject"),
        ({"destination": {"server": "s"}}, "destination.namespace"),
        ({"destination": {"namespace": "x"}}, "destination.server"),
        ({"source": None}, "no source"),
        ({"source": {"targetRevision": "main", "path": "p"}}, "without repoURL"),
        ({"source": {"repoURL": "r", "path": "p"}}, "targetRevision"),
        ({"source": {"repoURL": "r", "chart": "c", "targetRevision": "*"}}, "pin chart"),
        ({"source": {"repoURL": "r", "targetRevision": "main"}}, "path, chart or ref"),
        ({"syncPolicy": {"automated": {"prune": True}}}, "selfHeal"),
    ],
)
def test_app_problems(changes, fragment):
    errors = gitops.validate_application(app(**changes))
    assert any(fragment in e for e in errors), errors


def test_app_namespace_and_kind():
    a = copy.deepcopy(APP)
    a["metadata"]["namespace"] = "default"
    assert any("argocd namespace" in e for e in gitops.validate_application(a))
    assert gitops.validate_application({"kind": "Deployment"}) == ["not an argoproj.io/v1alpha1 Application"]


def test_projects():
    good = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "AppProject",
        "metadata": {"name": "p"},
        "spec": {"sourceRepos": ["https://git/x.git"], "destinations": [{"namespace": "x", "server": "s"}]},
    }
    assert gitops.validate_project(good) == []
    bad = copy.deepcopy(good)
    bad["spec"] = {"sourceRepos": ["*"], "destinations": [{"namespace": "*"}]}
    errors = gitops.validate_project(bad)
    assert len(errors) == 2
    empty = copy.deepcopy(good)
    empty["spec"]["destinations"] = []
    assert gitops.validate_project(empty) == ["p: no destinations"]
    assert gitops.validate_project({"kind": "Application"}) == ["not an argoproj.io/v1alpha1 AppProject"]
