#!/usr/bin/env bash
# Random Grafana admin password in monitoring/grafana-admin (idempotent).
set -euo pipefail
NS=${1:-monitoring}
kubectl get namespace "$NS" >/dev/null 2>&1 || kubectl create namespace "$NS"
if kubectl -n "$NS" get secret grafana-admin >/dev/null 2>&1; then
  echo "Secret $NS/grafana-admin already exists; keeping it."
  exit 0
fi
envfile=$(mktemp)
trap 'rm -f "$envfile"' EXIT
chmod 600 "$envfile"
printf 'admin-user=admin\nadmin-password=%s\n' "$(openssl rand -hex 16)" >"$envfile"
kubectl -n "$NS" create secret generic grafana-admin --from-env-file="$envfile"
echo "Created Secret $NS/grafana-admin. Show the password with: make grafana-password"
