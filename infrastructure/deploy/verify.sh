#!/usr/bin/env bash
# Check a running API from outside, the way the app reaches it. Changes nothing.
#   verify.sh https://api.example.com staging|production [deploy|rollback]
set -euo pipefail
BASE="${1:?address}"
ENVIRONMENT="${2:?staging or production}"
MODE="${3:-deploy}"
API="$BASE/api/v1"
body="$(mktemp)"
trap 'rm -f "$body"' EXIT
failed=0

# check <what> <expected status> <curl arguments...>
check() {
  local what="$1" expected="$2" status
  shift 2
  status="$(curl -sS -o "$body" -w '%{http_code}' --max-time 15 --retry 5 --retry-delay 5 --retry-connrefused "$@" || true)"
  if [ "$status" = "$expected" ]; then
    echo "ok    $what ($status)"
  else
    echo "FAIL  $what: expected $expected, got $status"
    failed=1
  fi
}

check "the API answers" 200 "$API/health/live"
if [ "$MODE" = rollback ]; then
  # The database may be ahead of an older image; "ready" is then 503 by design.
  curl -sS --max-time 15 -o "$body" "$API/health/ready" || true
  if jq -e '.checks.database == "ok"' "$body" > /dev/null; then
    echo "ok    the database answers (migrations: $(jq -r .checks.migrations "$body"))"
  else
    echo "FAIL  the database does not answer"
    failed=1
  fi
else
  check "the database answers and is migrated" 200 "$API/health/ready"
fi
check "customer data needs a sign-in" 401 "$API/customers"
check "a wrong password is refused" 401 -X POST -H 'Content-Type: application/json' \
  -d '{"email":"deploy-check@example.com","password":"not-a-real-password"}' "$API/auth/login"
if [ "$ENVIRONMENT" = production ]; then
  check "the API documentation is off" 404 "$BASE/docs"
fi
exit "$failed"
