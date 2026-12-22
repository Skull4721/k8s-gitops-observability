"""Parsing helpers for Kubernetes manifests."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

import yaml

Manifest = dict[str, Any]

# Kinds that run long-lived pods (need probes) vs. run-to-completion pods.
LONG_RUNNING_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet"})
BATCH_KINDS = frozenset({"Job", "CronJob"})
WORKLOAD_KINDS = LONG_RUNNING_KINDS | BATCH_KINDS | {"Pod"}


class _ManifestLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep)
        if len(data) != len(node.value):
            raise ValueError("duplicate mapping key")
        return data


def load_all(text: str) -> list[Manifest]:
    """Parse a multi-document YAML string, dropping empty documents."""
    docs = []
    for doc in yaml.load_all(text, Loader=_ManifestLoader):
        if doc is None:
            continue
        if not isinstance(doc, dict):
            raise ValueError(f"expected a mapping per YAML document, got {type(doc).__name__}")
        if doc.get("kind") == "List":
            items = doc.get("items")
            if not isinstance(items, list) or any(
                not isinstance(i, dict) or i.get("kind") == "List" for i in items
            ):
                raise ValueError("expected a flat Kubernetes List of resources")
            docs.extend(items)
        else:
            docs.append(doc)
    return docs


def ref(doc: Manifest) -> str:
    """Human-readable 'Kind/name' for messages."""
    return f"{doc.get('kind', '?')}/{doc.get('metadata', {}).get('name', '?')}"


def pod_template(doc: Manifest) -> Manifest | None:
    """Return the pod template (metadata + spec) of a workload, or None."""
    kind = doc.get("kind")
    spec = doc.get("spec") or {}
    if kind == "Pod":
        return {"metadata": doc.get("metadata") or {}, "spec": spec}
    if kind == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    if kind in WORKLOAD_KINDS:
        return spec.get("template")
    return None


def pod_spec(doc: Manifest) -> Manifest | None:
    template = pod_template(doc)
    return None if template is None else (template.get("spec") or {})


def pod_labels(doc: Manifest) -> dict[str, str]:
    template = pod_template(doc) or {}
    return dict((template.get("metadata") or {}).get("labels") or {})


def iter_containers(spec: Manifest) -> Iterator[tuple[str, Manifest]]:
    """Yield ('containers'|'initContainers', container) pairs."""
    for field in ("initContainers", "containers"):
        for container in spec.get(field) or []:
            yield field, container


def workloads(docs: Iterable[Manifest]) -> list[Manifest]:
    return [d for d in docs if d.get("kind") in WORKLOAD_KINDS]


def selector_matches(match_labels: dict[str, str], labels: dict[str, str]) -> bool:
    """matchLabels semantics: every selector pair must be present. {} selects all."""
    return all(labels.get(k) == v for k, v in match_labels.items())
