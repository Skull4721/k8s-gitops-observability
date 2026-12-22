#!/usr/bin/env bash
# Create the app Secret for a local cluster with random values.
#   scripts/create-dev-secrets.sh <namespace> <secret name> <release fullname>
# Idempotent: an existing Secret is left alone, because the database volume
# was initialised with its password. Production uses external-secrets or
# sealed-secrets instead.
set -euo pipefail
KUBE_CONTEXT=${KUBE_CONTEXT:-kind-fleet-dvir}
umask 077

NS=${1:?namespace}
NAME=${2:?secret name}
FULLNAME=${3:?release fullname, e.g. fleet-dvir}

kubectl --context "$KUBE_CONTEXT" get namespace "$NS" >/dev/null 2>&1 || kubectl --context "$KUBE_CONTEXT" create namespace "$NS"
if kubectl --context "$KUBE_CONTEXT" -n "$NS" get secret "$NAME" >/dev/null 2>&1; then
  echo "Secret $NS/$NAME already exists; keeping it."
  exit 0
fi

rand() { openssl rand -hex "$1"; }
pg_password=$(rand 16)
jwt_secret=$(rand 32)

# Write to a private temp file so the values never appear in `ps` output.
envfile=$(mktemp)
trap 'rm -f "$envfile"' EXIT
chmod 600 "$envfile"
cat >"$envfile" <<ENV
POSTGRES_PASSWORD=$pg_password
JWT_SECRET=$jwt_secret
DATABASE_URL=postgresql+psycopg://dvir:$pg_password@$FULLNAME-postgresql:5432/dvir
ENV
kubectl --context "$KUBE_CONTEXT" -n "$NS" create secret generic "$NAME" --from-env-file="$envfile"
echo "Created Secret $NS/$NAME with random credentials."
