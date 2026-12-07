"""Policy checks for the fleet-dvir platform repo.

Pure functions over parsed YAML/JSON (plain dicts), so they can be unit
tested without a cluster, Helm or Prometheus. The CLI in ``cli.py`` is the
only part that touches files.
"""

__all__ = ["checks", "gitops", "manifests", "monitoring"]
