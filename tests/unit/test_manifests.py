from __future__ import annotations

import pytest

from k8spolicy import manifests
from tests.factories import workload


def test_load_all_skips_empty_documents():
    docs = manifests.load_all("---\n# comment only\n---\nkind: A\n---\n\n---\nkind: B\n")
    assert [d["kind"] for d in docs] == ["A", "B"]


def test_load_all_rejects_non_mapping_documents():
    with pytest.raises(ValueError, match="mapping"):
        manifests.load_all("- a\n- b\n")


@pytest.mark.parametrize("kind", ["Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"])
def test_pod_spec_for_every_workload_kind(kind):
    spec = manifests.pod_spec(workload(kind))
    assert spec["containers"][0]["name"] == "app"
    assert manifests.pod_labels(workload(kind))["app.kubernetes.io/component"] == "api"


def test_non_workload_has_no_pod_spec():
    assert manifests.pod_spec({"kind": "Service", "spec": {}}) is None
    assert manifests.pod_labels({"kind": "Service"}) == {}


def test_ref_tolerates_missing_metadata():
    assert manifests.ref({}) == "?/?"
    assert manifests.ref({"kind": "Service", "metadata": {"name": "x"}}) == "Service/x"


def test_selector_matches():
    assert manifests.selector_matches({}, {"a": "1"})
    assert manifests.selector_matches({"a": "1"}, {"a": "1", "b": "2"})
    assert not manifests.selector_matches({"a": "1"}, {"a": "2"})
