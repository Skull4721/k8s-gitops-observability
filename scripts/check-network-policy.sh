#!/usr/bin/env bash
# Prove the NetworkPolicies work: the web pod may call the API, a random pod may not.
#   scripts/check-network-policy.sh <namespace> <release fullname>
# Exit 0 = enforced, 2 = the cluster's CNI doesn't enforce NetworkPolicies.
set -euo pipefail
KUBE_CONTEXT=${KUBE_CONTEXT:-kind-fleet-dvir}
umask 077
NS=${1:?namespace}
FULLNAME=${2:?release fullname}
api="http://$FULLNAME-api.$NS.svc.cluster.local:8000/health"

kubectl --context "$KUBE_CONTEXT" -n "$NS" exec "deploy/$FULLNAME-web" -- wget -qO- -T 5 "$api" >/dev/null
echo "ok   web -> api allowed"

probe="np-probe-$RANDOM"
kubectl --context "$KUBE_CONTEXT" -n "$NS" run "$probe" --image=busybox:1.37 --restart=Never --command -- sleep 120
trap 'kubectl --context "$KUBE_CONTEXT" -n "$NS" delete pod "$probe" --wait=false --ignore-not-found' EXIT
kubectl --context "$KUBE_CONTEXT" -n "$NS" wait --for=condition=Ready "pod/$probe" --timeout=60s
kubectl --context "$KUBE_CONTEXT" -n "$NS" exec "$probe" -- nslookup "$FULLNAME-api.$NS.svc.cluster.local" >/dev/null
# Only the in-pod process can declare a timeout. API and exec errors fail the check.
outcome=$(kubectl --context "$KUBE_CONTEXT" -n "$NS" exec "$probe" -- sh -c '
  if msg=$(wget -O /dev/null -T 5 "$1" 2>&1); then
    echo reachable
  elif echo "$msg" | grep -Ei "timed out|timeout" >/dev/null; then
    echo timeout
  else
    exit 1
  fi
' sh "$api")
case "$outcome" in
  reachable) echo "Unlabelled pod reached the API" >&2; exit 2 ;;
  timeout) echo "Unlabelled pod timed out while the web tier had access" ;;
  *) exit 1 ;;
esac
