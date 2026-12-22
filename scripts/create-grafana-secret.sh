#!/usr/bin/env bash
# Random Grafana admin password in monitoring/grafana-admin (idempotent).
set -euo pipefail
KUBE_CONTEXT=${KUBE_CONTEXT:-kind-fleet-dvir}
umask 077
NS=${1:-monitoring}
kubectl --context "$KUBE_CONTEXT" get namespace "$NS" >/dev/null 2>&1 || kubectl --context "$KUBE_CONTEXT" create namespace "$NS"
if kubectl --context "$KUBE_CONTEXT" -n "$NS" get secret grafana-admin >/dev/null 2>&1; then
  echo "Secret $NS/grafana-admin already exists; keeping it."
  exit 0
fi
envfile=$(mktemp)
trap 'rm -f "$envfile"' EXIT
chmod 600 "$envfile"
password=$(openssl rand -hex 24)
printf 'admin-user=admin\nadmin-password=%s\n' "$password" >"$envfile"
kubectl --context "$KUBE_CONTEXT" -n "$NS" create secret generic grafana-admin --from-env-file="$envfile"
echo "Created Secret $NS/grafana-admin."
