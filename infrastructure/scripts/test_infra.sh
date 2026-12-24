#!/usr/bin/env sh
# Run the infrastructure tests against the running development stack.
#   sh infrastructure/scripts/test_infra.sh              core checks
#   sh infrastructure/scripts/test_infra.sh monitoring   + Prometheus/Grafana/Loki checks
# Note: these restart and briefly stop the db container (persistence and recovery tests).
set -eu
cd "$(dirname "$0")/../.."
PROFILES="--profile test"
[ "${1:-}" = "monitoring" ] && PROFILES="--profile monitoring --profile test"
# shellcheck disable=SC2086
docker compose --env-file ../.env $PROFILES run --rm --build infra-tests
