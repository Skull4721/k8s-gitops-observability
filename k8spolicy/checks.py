"""Workload policies a platform team would enforce in CI (or with Kyverno/Gatekeeper).

Each check takes parsed manifests and returns a list of Violations; an empty
list means the manifests pass.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .manifests import (
    LONG_RUNNING_KINDS,
    Manifest,
    iter_containers,
    pod_labels,
    pod_spec,
    ref,
    selector_matches,
    workloads,
)


@dataclass(frozen=True)
class Violation:
    rule: str
    resource: str
    message: str

    def __str__(self) -> str:
        return f"[{self.rule}] {self.resource}: {self.message}"


# ------------------------------------------------------------------ resources
def check_resources(docs: Iterable[Manifest]) -> list[Violation]:
    """Every container (init containers too) sets CPU/memory requests and a memory limit.

    CPU limits are optional on purpose: they cause throttling, while a memory
    limit is what protects the node.
    """
    out = []
    for doc in workloads(docs):
        for field, c in iter_containers(pod_spec(doc) or {}):
            res = c.get("resources") or {}
            requests = res.get("requests") or {}
            limits = res.get("limits") or {}
            where = f"{ref(doc)} {field[:-1]} {c.get('name')!r}"
            missing = [f"requests.{k}" for k in ("cpu", "memory") if k not in requests]
            if "memory" not in limits:
                missing.append("limits.memory")
            if missing:
                out.append(Violation("resources", where, "missing " + ", ".join(missing)))
    return out


# ------------------------------------------------------------------ probes
def check_probes(docs: Iterable[Manifest]) -> list[Violation]:
    """Long-running containers need readiness and liveness probes.

    Jobs and init containers run to completion, so probes don't apply.
    """
    out = []
    for doc in workloads(docs):
        if doc.get("kind") not in LONG_RUNNING_KINDS:
            continue
        for c in (pod_spec(doc) or {}).get("containers") or []:
            missing = [p for p in ("readinessProbe", "livenessProbe") if not c.get(p)]
            if missing:
                out.append(
                    Violation(
                        "probes",
                        f"{ref(doc)} container {c.get('name')!r}",
                        "missing " + ", ".join(missing),
                    )
                )
    return out


# ------------------------------------------------------------------ security
def _effective(spec: Manifest, container: Manifest, key: str):
    """Container securityContext wins over the pod's (Kubernetes semantics)."""
    csc = container.get("securityContext") or {}
    if key in csc:
        return csc[key]
    return (spec.get("securityContext") or {}).get(key)


def check_security_context(docs: Iterable[Manifest]) -> list[Violation]:
    """runAsNonRoot, a non-zero UID, no privilege escalation, drop ALL capabilities."""
    out = []
    for doc in workloads(docs):
        spec = pod_spec(doc) or {}
        if any("hostPath" in v for v in spec.get("volumes") or []):
            out.append(Violation("security", ref(doc), "hostPath is not allowed"))
        if spec.get("hostNetwork") or spec.get("hostPID") or spec.get("hostIPC"):
            out.append(Violation("security", ref(doc), "host namespaces are not allowed"))
        for field, c in iter_containers(spec):
            where = f"{ref(doc)} {field[:-1]} {c.get('name')!r}"
            csc = c.get("securityContext") or {}
            problems = []
            if _effective(spec, c, "runAsNonRoot") is not True:
                problems.append("runAsNonRoot must be true")
            if _effective(spec, c, "runAsUser") == 0:
                problems.append("runAsUser must not be 0")
            if csc.get("privileged") is True:
                problems.append("privileged containers are not allowed")
            if csc.get("allowPrivilegeEscalation") is not False:
                problems.append("allowPrivilegeEscalation must be false")
            drops = [str(x).upper() for x in (csc.get("capabilities") or {}).get("drop") or []]
            if "ALL" not in drops:
                problems.append("capabilities.drop must include ALL")
            if (csc.get("capabilities") or {}).get("add"):
                problems.append("adding capabilities is not allowed")
            out.extend(Violation("security", where, p) for p in problems)
    return out


# ------------------------------------------------------------------ images
_DIGEST = re.compile(r"@sha256:[a-f0-9]{64}$")


def image_tag(image: str) -> str | None:
    """Return the tag of an image reference, or None if it has none.

    Handles registry ports ("registry:5000/app:1.2") and digests.
    """
    if _DIGEST.search(image):
        return None
    last = image.rsplit("/", 1)[-1]
    if ":" not in last:
        return None
    return last.rsplit(":", 1)[1]


def check_image_tags(docs: Iterable[Manifest]) -> list[Violation]:
    """Images must be pinned: an explicit tag other than 'latest', or a digest."""
    out = []
    for doc in workloads(docs):
        for field, c in iter_containers(pod_spec(doc) or {}):
            image = str(c.get("image") or "")
            where = f"{ref(doc)} {field[:-1]} {c.get('name')!r}"
            if not image:
                out.append(Violation("image-tag", where, "no image set"))
            elif _DIGEST.search(image):
                continue
            elif (
                "@" in image
                or not (tag := image_tag(image))
                or not re.fullmatch(r"[\w][\w.-]{0,127}", tag, re.ASCII)
            ):
                out.append(Violation("image-tag", where, f"{image!r} has no tag (implies latest)"))
            elif tag == "latest":
                out.append(Violation("image-tag", where, f"{image!r} uses the latest tag"))
    return out


# ------------------------------------------------------------------ network policies
def _is_default_deny(np: Manifest) -> bool:
    spec = np.get("spec") or {}
    types = set(spec.get("policyTypes") or [])
    return {"Ingress", "Egress"} <= types and not spec.get("ingress") and not spec.get("egress")


def _np_selects(np: Manifest, doc: Manifest, labels: dict[str, str]) -> bool:
    def namespace(resource: Manifest) -> str:
        return (resource.get("metadata") or {}).get("namespace") or "default"

    if namespace(np) != namespace(doc):
        return False
    selector = (np.get("spec") or {}).get("podSelector") or {}
    if selector.get("matchExpressions"):
        return False  # not evaluated here; be conservative
    return selector_matches(selector.get("matchLabels") or {}, labels)


def check_network_policies(docs: Iterable[Manifest]) -> list[Violation]:
    """A default-deny policy covers every workload, and each workload also has
    at least one allow policy (otherwise it would be cut off completely)."""
    docs = list(docs)
    nps = [d for d in docs if d.get("kind") == "NetworkPolicy"]
    deny = [np for np in nps if _is_default_deny(np)]
    allow = [
        np for np in nps if any((np.get("spec") or {}).get(direction) for direction in ("ingress", "egress"))
    ]
    if not deny:
        return [Violation("network-policy", "*", "no default-deny NetworkPolicy found")]
    out = []
    for doc in workloads(docs):
        labels = pod_labels(doc)
        if not any(_np_selects(np, doc, labels) for np in deny):
            out.append(Violation("network-policy", ref(doc), "not covered by a default-deny policy"))
        if not any(_np_selects(np, doc, labels) for np in allow):
            out.append(Violation("network-policy", ref(doc), "no allow policy selects this workload"))
    return out


# ------------------------------------------------------------------ secrets
# Anchored at the end so PASSWORD_ITERATIONS or TOKEN_MINUTES aren't flagged.
SENSITIVE_NAME = re.compile(
    r"(PASS|PASSWD|PASSWORD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|DATABASE_URL|DSN)$", re.I
)
URL_CREDENTIALS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@", re.I)


def check_no_hardcoded_secrets(
    docs: Iterable[Manifest], allowed_secrets: Iterable[str] = ()
) -> list[Violation]:
    """Secrets come from Secret references, never from literal values.

    - env vars with a sensitive name must use valueFrom, not value
    - no literal value may embed URL credentials (scheme://user:pass@host)
    - no Secret object may carry data, unless its name is explicitly allowed
      (the chart's generated-secret fallback for quick local installs)
    """
    allowed = set(allowed_secrets)
    out = []
    docs = list(docs)
    for doc in workloads(docs):
        for field, c in iter_containers(pod_spec(doc) or {}):
            where = f"{ref(doc)} {field[:-1]} {c.get('name')!r}"
            for env in c.get("env") or []:
                if "value" not in env:
                    continue
                value = "" if env["value"] is None else str(env["value"])
                if SENSITIVE_NAME.search(str(env.get("name", ""))) and value:
                    out.append(
                        Violation("secrets", where, f"env {env.get('name')} is a literal; use secretKeyRef")
                    )
                elif URL_CREDENTIALS.search(value):
                    out.append(
                        Violation("secrets", where, f"env {env.get('name')} embeds credentials in a URL")
                    )
    for doc in docs:
        if doc.get("kind") == "ConfigMap":
            for key, value in (doc.get("data") or {}).items():
                if SENSITIVE_NAME.search(str(key)) or URL_CREDENTIALS.search(str(value)):
                    out.append(
                        Violation("secrets", ref(doc), f"key {key} looks like a secret in a ConfigMap")
                    )
            continue
        if doc.get("kind") != "Secret":
            continue
        name = (doc.get("metadata") or {}).get("name")
        if (doc.get("data") or doc.get("stringData")) and name not in allowed:
            out.append(
                Violation("secrets", ref(doc), "Secret with inline data; use an existing/external secret")
            )
    return out


def find_secret_values(values: object, path: str = "") -> list[str]:
    """Paths of non-empty values under sensitive-looking keys in a Helm values tree."""
    found: list[str] = []
    if isinstance(values, dict):
        for key, val in values.items():
            sub = f"{path}.{key}" if path else str(key)
            key_is_sensitive = bool(re.search(r"(password|secret|token|apikey|api_key)$", str(key), re.I))
            # existingSecret / secretName hold a *name*, not a secret.
            is_reference = bool(re.search(r"(existingsecret|secretname)$", str(key), re.I))
            if key_is_sensitive and not is_reference and isinstance(val, (str, int, float)) and val != "":
                found.append(sub)
            else:
                found.extend(find_secret_values(val, sub))
    elif isinstance(values, list):
        for i, item in enumerate(values):
            found.extend(find_secret_values(item, f"{path}[{i}]"))
    elif isinstance(values, str) and URL_CREDENTIALS.search(values):
        found.append(path)
    return found


# ------------------------------------------------------------------ all
ALL_CHECKS: tuple[Callable[[list[Manifest]], list[Violation]], ...] = (
    check_resources,
    check_probes,
    check_security_context,
    check_image_tags,
    check_network_policies,
)


def run_all(docs: Iterable[Manifest], allowed_secrets: Iterable[str] = ()) -> list[Violation]:
    docs = list(docs)
    out: list[Violation] = []
    for check in ALL_CHECKS:
        out.extend(check(docs))
    out.extend(check_no_hardcoded_secrets(docs, allowed_secrets))
    return out
