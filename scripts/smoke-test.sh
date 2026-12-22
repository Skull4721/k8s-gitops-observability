#!/usr/bin/env bash
# End-to-end checks against a deployed release, through kubectl --context "$KUBE_CONTEXT" port-forward.
#   scripts/smoke-test.sh <namespace> <release fullname> [check-metrics 0|1]
# 1. web /healthz          nginx is serving
# 2. web /api/health       nginx -> API -> PostgreSQL (the real request path)
# 3. web /api/metrics      must be 404 (metrics are internal only)
# 4. api /metrics          only with check-metrics=1 (image built with the patch)
set -euo pipefail
KUBE_CONTEXT=${KUBE_CONTEXT:-kind-fleet-dvir}
umask 077

NS=${1:?namespace}
FULLNAME=${2:?release fullname}
CHECK_METRICS=${3:-0}
WEB_PORT=${WEB_PORT:-18080}
API_PORT=${API_PORT:-18000}
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

forward() { # service local:remote
  kubectl --context "$KUBE_CONTEXT" -n "$NS" port-forward "svc/$1" "$2" >/dev/null 2>&1 &
  pids+=("$!")
}

wait_for() { # url
  for _ in $(seq 1 30); do
    kill -0 "${pids[-1]}" || return 1
    curl --max-time 5 -fsS -o /dev/null "$1" 2>/dev/null && return 0
    sleep 1
  done
  echo "FAIL: $1 did not answer" >&2
  return 1
}

forward "$FULLNAME-web" "$WEB_PORT:80"
wait_for "http://127.0.0.1:$WEB_PORT/healthz"
echo "ok   web /healthz"

body=$(curl --max-time 5 -fsS "http://127.0.0.1:$WEB_PORT/api/health")
[[ "$body" == *'"status":"ok"'* ]] || { echo "FAIL: /api/health returned: $body" >&2; exit 1; }
echo "ok   web /api/health -> $body"

code=$(curl --max-time 5 -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$WEB_PORT/api/metrics")
[[ "$code" == "404" ]] || { echo "FAIL: /api/metrics is reachable through the web tier ($code)" >&2; exit 1; }
echo "ok   web /api/metrics is blocked (404)"

if [[ "$CHECK_METRICS" == "1" ]]; then
  forward "$FULLNAME-api" "$API_PORT:8000"
  wait_for "http://127.0.0.1:$API_PORT/metrics"
  curl --max-time 5 -fsS "http://127.0.0.1:$WEB_PORT/api/health" >/dev/null
  curl --max-time 5 -fsS "http://127.0.0.1:$API_PORT/metrics" | grep '^http_request_duration_highr_seconds_bucket' >/dev/null \
    || { echo "FAIL: /metrics has no request histogram" >&2; exit 1; }
  echo "ok   api /metrics exposes request metrics"
fi
echo "Smoke test passed."
