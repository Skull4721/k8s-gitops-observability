"""Small builders for synthetic manifests used by the unit tests."""

from __future__ import annotations

import copy
from typing import Any

GOOD_CONTAINER: dict[str, Any] = {
    "name": "app",
    "image": "registry.example.com/app:1.2.3",
    "resources": {"requests": {"cpu": "100m", "memory": "64Mi"}, "limits": {"memory": "128Mi"}},
    "readinessProbe": {"httpGet": {"path": "/health", "port": 8000}},
    "livenessProbe": {"tcpSocket": {"port": 8000}},
    "securityContext": {
        "runAsNonRoot": True,
        "runAsUser": 10001,
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    },
}

LABELS = {
    "app.kubernetes.io/name": "demo",
    "app.kubernetes.io/instance": "demo",
    "app.kubernetes.io/component": "api",
}


def container(**overrides: Any) -> dict[str, Any]:
    c = copy.deepcopy(GOOD_CONTAINER)
    for key, value in overrides.items():
        if value is None:
            c.pop(key, None)
        else:
            c[key] = value
    return c


def workload(kind: str = "Deployment", containers=None, init=None, labels=None, pod_extra=None) -> dict:
    spec: dict[str, Any] = {"containers": containers if containers is not None else [container()]}
    if init is not None:
        spec["initContainers"] = init
    spec.update(pod_extra or {})
    template = {"metadata": {"labels": dict(labels or LABELS)}, "spec": spec}
    if kind == "Pod":
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": "p", **template["metadata"]},
            "spec": spec,
        }
    if kind == "CronJob":
        return {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "metadata": {"name": "cj"},
            "spec": {"schedule": "* * * * *", "jobTemplate": {"spec": {"template": template}}},
        }
    return {"apiVersion": "apps/v1", "kind": kind, "metadata": {"name": "w"}, "spec": {"template": template}}


def netpol(name: str, match_labels: dict, ingress=None, egress=None, types=("Ingress", "Egress")) -> dict:
    spec: dict[str, Any] = {"podSelector": {"matchLabels": match_labels}, "policyTypes": list(types)}
    if ingress is not None:
        spec["ingress"] = ingress
    if egress is not None:
        spec["egress"] = egress
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name},
        "spec": spec,
    }


DEFAULT_DENY = netpol("deny", {"app.kubernetes.io/instance": "demo"})
ALLOW_API = netpol("api", LABELS, ingress=[{"from": [{"podSelector": {}}]}])
