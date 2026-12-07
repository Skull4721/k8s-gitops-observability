"""Shared fixtures. Helm/promtool-dependent tests skip with a clear reason when
the binaries aren't installed (CI installs both)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from k8spolicy.manifests import load_all

REPO = Path(__file__).resolve().parent.parent
CHART = REPO / "charts" / "fleet-dvir"


def _binary(env_var: str, name: str) -> str | None:
    return os.environ.get(env_var) or shutil.which(name)


HELM = _binary("HELM_BIN", "helm")
PROMTOOL = _binary("PROMTOOL_BIN", "promtool")

needs_helm = pytest.mark.skipif(
    HELM is None,
    reason="helm is not installed here (download blocked or missing); CI renders the chart. "
    "Install helm or set HELM_BIN to run these tests.",
)
needs_promtool = pytest.mark.skipif(
    PROMTOOL is None, reason="promtool is not installed; set PROMTOOL_BIN or run `make rules-test` in CI"
)


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def render(*args: str, namespace: str = "fleet-dvir-dev") -> list[dict]:
    """helm template with the given extra args; returns parsed documents."""
    assert HELM is not None
    cmd = [HELM, "template", "fleet-dvir", str(CHART), "-n", namespace, *args]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AssertionError(f"helm template failed:\n{result.stderr}")
    return load_all(result.stdout)


def render_error(*args: str) -> str:
    """Render expecting failure; returns stderr."""
    assert HELM is not None
    cmd = [HELM, "template", "fleet-dvir", str(CHART), *args]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode != 0, "expected helm template to fail"
    return result.stderr


@pytest.fixture(scope="session")
def repo() -> Path:
    return REPO
