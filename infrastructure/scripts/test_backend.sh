#!/usr/bin/env sh
# Run the backend test suite inside the api container.
#   sh infrastructure/scripts/test_backend.sh            fast: in-memory SQLite
#   sh infrastructure/scripts/test_backend.sh postgres   PostgreSQL + migration round trip
# The PostgreSQL mode uses two disposable databases (field_service_test, ..._migrations) in
# the stack's db container. They are created if missing and wiped by the tests; the
# development database itself is never touched.
set -eu
cd "$(dirname "$0")/../.."
if [ "${1:-}" = "postgres" ]; then
  for d in field_service_test field_service_test_migrations; do
    docker compose --env-file ../.env exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d postgres -tAc \"select 1 from pg_database where datname='$d'\" | grep -q 1 || createdb -U \"\$POSTGRES_USER\" $d" < /dev/null
  done
  docker compose --env-file ../.env exec -T api sh -c 'export TEST_DATABASE_URL="${DATABASE_URL%/*}/field_service_test" TEST_MIGRATIONS_DATABASE_URL="${DATABASE_URL%/*}/field_service_test_migrations"; pytest -v' < /dev/null
else
  docker compose --env-file ../.env exec -T api pytest -v < /dev/null
fi
