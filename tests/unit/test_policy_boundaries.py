import pytest

from k8spolicy import checks, cli, gitops, manifests
from tests.factories import ALLOW_API, DEFAULT_DENY, container, netpol, workload


def test_network_rules_are_namespaced():
    app = workload()
    app["metadata"]["namespace"] = "other"
    assert len(checks.check_network_policies([app, DEFAULT_DENY, ALLOW_API])) == 2


def test_one_way_deny_does_not_grant_access():
    assert checks.check_network_policies([workload(), DEFAULT_DENY, netpol("deny", {}, types=("Ingress",))])


@pytest.mark.parametrize("value", ["app:", "app@sha256:bad", "app:bad tag"])
def test_unusable_images(value):
    assert checks.check_image_tags([workload(containers=[container(image=value)])])


def test_host_volume():
    assert checks.check_security_context([workload(pod_extra={"volumes": [{"hostPath": {"path": "/tmp"}}]})])


def test_inline_secret_in_list():
    assert checks.check_no_hardcoded_secrets(
        manifests.load_all("kind: List\nitems: [{kind: Secret, data: {k: xyz}}]")
    )
    assert checks.find_secret_values({"token": 0}) == ["token"]


def test_bad_input_hides_values(tmp_path, capsys):
    path = tmp_path / "invalid.yaml"
    path.write_text("password: first\npassword: sensitive-data")
    assert cli.main(["check", str(path)]) == 2
    assert "sensitive-data" not in capsys.readouterr().err


def test_gitops_policy_limits():
    assert gitops.sync_mode({"spec": {"syncPolicy": {"automated": {"enabled": False}}}}) == "manual"
    obj = {
        "apiVersion": gitops.ARGO_API,
        "kind": "Application",
        "spec": {"source": {"chart": "kps", "targetRevision": "3.*"}},
    }
    assert any("pin chart" in e for e in gitops.validate_application(obj))
    obj.update(kind="AppProject", spec={"clusterResourceWhitelist": [{"kind": "*"}]})
    assert any("cluster resources" in e for e in gitops.validate_project(obj))


def test_nested_lists_are_rejected():
    with pytest.raises(ValueError, match="flat Kubernetes List"):
        manifests.load_all("kind: List\nitems: [{kind: List, items: []}]")
