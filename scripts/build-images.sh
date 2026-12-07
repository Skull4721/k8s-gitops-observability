#!/usr/bin/env bash
# Build the fleet-dvir API and web images from a local clone.
#   scripts/build-images.sh <fleet-dvir clone> <tag> <public web URL> [patch-metrics 0|1]
# The clone is never modified: with patch-metrics=1 the backend is copied to a
# temp dir and app-patches/0001-add-prometheus-metrics.patch is applied there.
set -euo pipefail

SRC=${1:?path to a fleet-dvir clone}
TAG=${2:?image tag}
WEB_URL=${3:?public URL of the web app, e.g. http://localhost:8080}
PATCH_METRICS=${4:-0}
HERE=$(cd "$(dirname "$0")/.." && pwd)

[[ -f "$SRC/backend/Dockerfile" && -f "$SRC/frontend/Dockerfile" ]] || {
  echo "error: $SRC doesn't look like a fleet-dvir clone (backend/ and frontend/ Dockerfiles missing)" >&2
  exit 1
}
[[ "$TAG" != "latest" ]] || { echo "error: use an explicit tag, not latest" >&2; exit 1; }

backend="$SRC/backend"
if [[ "$PATCH_METRICS" == "1" ]]; then
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cp -R "$SRC/backend" "$work/backend"
  (cd "$work" && git apply --verbose "$HERE/app-patches/0001-add-prometheus-metrics.patch")
  backend="$work/backend"
  echo "Applied the metrics patch to a temporary copy of the backend."
fi

echo "Building fleet-dvir-api:$TAG"
docker build -t "fleet-dvir-api:$TAG" "$backend"

# The SPA calls the API through the web pods' /api proxy (same origin).
echo "Building fleet-dvir-web:$TAG (VITE_API_URL=$WEB_URL/api)"
docker build -t "fleet-dvir-web:$TAG" --build-arg "VITE_API_URL=$WEB_URL/api" "$SRC/frontend"
