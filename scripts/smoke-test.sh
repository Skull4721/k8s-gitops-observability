#!/usr/bin/env bash
# End-to-end checks against a deployed release, through kubectl port-forward.
#   scripts/smoke-test.sh <namespace> <release fullname> [check-metrics 0|1]
# 1. web /healthz          nginx is serving
# 2. web /api/health       nginx -> API -> PostgreSQL (the real request path)
# 3. web /api/metrics      must be 404 (metrics are internal only)
# 4. api /metrics          only with check-metrics=1 (image built with the patch)
set -euo pipefail

NS=${1:?namespace}
FULLNAME=${2:?release fullname}
CHECK_METRICS=${3:-0}
WEB_PORT=${WEB_PORT:-18080}
API_PORT=${API_PORT:-18000}
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

forward() { # service local:remote
  kubectl -n "$NS" port-forward "svc/$1" "$2" >/dev/null 2>&1 &
  pids+=($!)
}

wait_for() { # url
  for _ in $(seq 1 30); do
    curl -fsS -o /dev/null "$1" 2>/dev/null && return 0
    sleep 1
  done
  echo "FAIL: $1 did not answer" >&2
  return 1
}

forward "$FULLNAME-web" "$WEB_PORT:80"
wait_for "http://127.0.0.1:$WEB_PORT/healthz"
echo "ok   web /healthz"

body=$(curl -fsS "http://127.0.0.1:$WEB_PORT/api/health")
[[ "$body" == *'"status":"ok"'* ]] || { echo "FAIL: /api/health returned: $body" >&2; exit 1; }
echo "ok   web /api/health -> $body"

code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$WEB_PORT/api/metrics")
[[ "$code" == "404" ]] || { echo "FAIL: /api/metrics is reachable through the web tier ($code)" >&2; exit 1; }
echo "ok   web /api/metrics is blocked (404)"

if [[ "$CHECK_METRICS" == "1" ]]; then
  forward "$FULLNAME-api" "$API_PORT:8000"
  wait_for "http://127.0.0.1:$API_PORT/metrics"
  curl -fsS "http://127.0.0.1:$WEB_PORT/api/health" >/dev/null
  curl -fsS "http://127.0.0.1:$API_PORT/metrics" | grep -q '^http_request_duration_highr_seconds_bucket' \
    || { echo "FAIL: /metrics has no request histogram" >&2; exit 1; }
  echo "ok   api /metrics exposes request metrics"
fi
echo "Smoke test passed."
