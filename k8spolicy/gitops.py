"""Checks for Argo CD Application / AppProject manifests."""

from __future__ import annotations

import re
from typing import Any

ARGO_API = "argoproj.io/v1alpha1"


def sources(app: dict[str, Any]) -> list[dict[str, Any]]:
    """An Application has either `source` or `sources` (multi-source)."""
    spec = app.get("spec") or {}
    if spec.get("sources"):
        return list(spec["sources"])
    return [spec["source"]] if spec.get("source") else []


def sync_mode(app: dict[str, Any]) -> str:
    """'automated' when Argo CD syncs on its own, otherwise 'manual'."""
    policy = (app.get("spec") or {}).get("syncPolicy") or {}
    automated = policy.get("automated")
    return "automated" if isinstance(automated, dict) and automated.get("enabled") is not False else "manual"


def validate_application(app: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if app.get("apiVersion") != ARGO_API or app.get("kind") != "Application":
        return [f"not an {ARGO_API} Application"]
    meta = app.get("metadata") or {}
    name = meta.get("name", "?")
    spec = app.get("spec") or {}
    if meta.get("namespace") != "argocd":
        errors.append(f"{name}: Applications must live in the argocd namespace")
    if not spec.get("project") or spec.get("project") == "default":
        errors.append(f"{name}: use a dedicated AppProject, not 'default'")
    dest = spec.get("destination") or {}
    if not dest.get("namespace"):
        errors.append(f"{name}: destination.namespace is required")
    if not (dest.get("server") or dest.get("name")):
        errors.append(f"{name}: destination.server or destination.name is required")
    srcs = sources(app)
    if not srcs:
        errors.append(f"{name}: no source")
    for src in srcs:
        if not src.get("repoURL"):
            errors.append(f"{name}: source without repoURL")
        rev = str(src.get("targetRevision", ""))
        if not rev:
            errors.append(f"{name}: source {src.get('repoURL')} needs a targetRevision")
        if src.get("chart") and not re.fullmatch(r"\d+\.\d+\.\d+", rev):
            errors.append(f"{name}: pin chart {src['chart']} to a version, not {rev!r}")
        if not (src.get("path") or src.get("chart") or src.get("ref")):
            errors.append(f"{name}: source needs path, chart or ref")
    automated = ((spec.get("syncPolicy") or {}).get("automated")) or {}
    if sync_mode(app) == "automated" and automated.get("selfHeal") is not True:
        errors.append(f"{name}: automated sync without selfHeal lets manual drift linger")
    return errors


def validate_project(project: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if project.get("apiVersion") != ARGO_API or project.get("kind") != "AppProject":
        return [f"not an {ARGO_API} AppProject"]
    spec = project.get("spec") or {}
    name = (project.get("metadata") or {}).get("name", "?")
    for rule in spec.get("clusterResourceWhitelist") or []:
        if "*" in (rule.get("kind"), rule.get("group")):
            errors.append(f"{name}: specify the allowed cluster resources")
    if any("*" in src for src in spec.get("sourceRepos") or []):
        errors.append(f"{name}: sourceRepos must not be '*'")
    for dest in spec.get("destinations") or []:
        if "*" in dest.get("namespace", "") or "*" in dest.get("server", ""):
            errors.append(f"{name}: destinations must name namespaces, not '*'")
    if not spec.get("destinations"):
        errors.append(f"{name}: no destinations")
    return errors
