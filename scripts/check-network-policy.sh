#!/usr/bin/env bash
# Prove the NetworkPolicies work: the web pod may call the API, a random pod may not.
#   scripts/check-network-policy.sh <namespace> <release fullname>
# Exit 0 = enforced, 2 = the cluster's CNI doesn't enforce NetworkPolicies.
set -euo pipefail
NS=${1:?namespace}
FULLNAME=${2:?release fullname}
api="http://$FULLNAME-api.$NS.svc.cluster.local:8000/health"

kubectl -n "$NS" exec "deploy/$FULLNAME-web" -- wget -qO- -T 5 "$api" >/dev/null
echo "ok   web -> api allowed"

if kubectl -n "$NS" run "np-probe-$RANDOM" --image=busybox:1.36 --restart=Never --rm -i --quiet \
     --command -- wget -qO- -T 5 "$api" >/dev/null 2>&1; then
  echo "WARN: an unlabelled pod reached the API. This cluster's CNI does not enforce NetworkPolicies." >&2
  exit 2
fi
echo "ok   unlabelled pod -> api blocked"
