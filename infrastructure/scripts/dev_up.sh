#!/usr/bin/env sh
# Start the development stack, wait for it to be healthy and print where everything is.
#   sh infrastructure/scripts/dev_up.sh              core services
#   sh infrastructure/scripts/dev_up.sh monitoring   + Prometheus/Grafana/Loki
set -eu
cd "$(dirname "$0")/../.."
[ -f ../.env ] || { echo "Missing shared workspace .env: copy .env.example to the workspace root and fill in the blanks" >&2; exit 1; }
PROFILES=""
[ "${1:-}" = "monitoring" ] && PROFILES="--profile monitoring"
# shellcheck disable=SC2086
docker compose --env-file ../.env $PROFILES up -d --build --wait --wait-timeout 180
docker compose --env-file ../.env $PROFILES ps
API_PORT=$(grep -E '^API_HOST_PORT=' ../.env | cut -d= -f2 | cut -d' ' -f1); API_PORT=${API_PORT:-8000}
echo
echo "API          http://localhost:${API_PORT}/docs"
echo "Readiness    http://localhost:${API_PORT}/api/v1/health/ready"
echo "Mailpit      http://localhost:8025"
[ -n "$PROFILES" ] && echo "Grafana      http://localhost:3000   Prometheus http://localhost:9090"
exit 0
